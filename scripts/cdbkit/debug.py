"""不依赖 TTY 的调试会话 API，供 MCP 与脚本复用。

CLI 的 `session` 仍走原来的交互循环；这里只提供进程内调用。
"""

import os
import re

from . import core, inspect as inspect_mod, report

WOW64_NOISE = "sxd 4000001f"


class DebugError(Exception):
    def __init__(self, code, message, extra=None):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.extra = extra or {}

    def as_dict(self):
        out = {"ok": False, "error": {"code": self.code, "message": self.message}}
        if self.extra:
            out["error"].update(self.extra)
        return out


def _ok(**payload):
    out = {"ok": True}
    out.update(payload)
    return out


def resolve_debugger(cdb=None, exe=None, pid=None, dump=None):
    """按目标架构选 cdb。返回 (opts 用的路径, bits, arch, wow64)。"""
    arch = core.target_arch(exe=exe, pid=pid, dump=dump)
    if arch == "arm64":
        raise DebugError("unsupported_arch", "ARM64 目标没有对应调试器，本 skill 不支持")
    bits = 32 if arch == "x86" else (64 if arch == "x64" else None)
    chosen = cdb or core.find_cdb()
    if not chosen:
        raise DebugError("no_debugger", "找不到 cdb.exe")
    if cdb:
        if bits == 64 and core.cdb_bits(cdb) == 32:
            raise DebugError("arch_mismatch", "32 位调试器不能调 64 位目标：%s" % cdb)
    elif bits == 32:
        chosen = core.cdb_for_bits(32, chosen)
    wow64 = bits == 32 and core.cdb_bits(chosen) == 64
    return chosen, bits, arch, wow64


def _check_file(path, label):
    if not path or not os.path.isfile(path):
        raise DebugError("not_found", "找不到%s：%s" % (label, path))
    if len(os.path.abspath(path)) > 258:
        raise DebugError("path_too_long",
                         "路径过长（Windows/cdb 限制 260）：%s" % path)


def _basename_reload(path):
    return os.path.basename(path)


class DebugSession(object):
    """一次只持有一个目标：launch / attach / dump。"""

    def __init__(self):
        self.session = None
        self.opts = None
        self.mode = None
        self.exe = None
        self.pid = None
        self.dump = None
        self.arch = None
        self.bits = None
        self.wow64 = False
        self.debugger = None
        self._at_start = False
        self._exited = False
        self._last_output = ""
        self._timeout = 60.0
        self._running = False

    def alive(self):
        return bool(self.session) and self.session.alive() and not self._exited

    def _require(self):
        if not self.session or not self.session.alive():
            raise DebugError("no_session", "当前没有活动的调试会话")

    def _require_stopped(self):
        self._require()
        if self._running:
            raise DebugError("target_running",
                             "目标正在运行，先 debug_wait 或 debug_interrupt")

    def _send(self, command, timeout=None):
        self._require_stopped()
        old = self.session.timeout
        if timeout is not None:
            self.session.timeout = timeout
        try:
            out = self.session.send(command)
        except TimeoutError:
            raise DebugError("timeout", "等待 cdb 输出超时：%s" % command)
        except Exception as exc:
            self._exited = True
            raise DebugError("session_ended", str(exc))
        finally:
            self.session.timeout = old
        self._last_output = out
        return out

    def _boot(self, argv, workdir, env, timeout, interrupt_on_timeout):
        self.close(kill=True)
        self._timeout = float(timeout or 60)
        self.session = core.Session(
            argv, workdir, env, timeout=self._timeout,
            interrupt_on_timeout=interrupt_on_timeout)
        try:
            banner = self.session.sync()
        except Exception as exc:
            self.session.close("q")
            self.session = None
            raise DebugError("launch_failed", str(exc))
        self._exited = False
        self._last_output = banner
        return banner

    def _after_start(self, reload_mods):
        if self.wow64:
            try:
                self._send(WOW64_NOISE)
            except DebugError:
                pass
        for mod in reload_mods:
            if not mod:
                continue
            name = mod if "." in os.path.basename(mod) else mod
            try:
                self._send(".reload /f %s" % name)
            except DebugError:
                pass
        try:
            self._send("l+t")
        except DebugError:
            pass
        self._at_start = self.mode == "launch"

    def launch(self, exe, args=None, sym=None, cdb=None, timeout=60,
               source_path=None, debug_heap=False, reload=None,
               interrupt_on_timeout=True):
        _check_file(exe, "可执行文件")
        exe = os.path.abspath(exe)
        debugger, bits, arch, wow64 = resolve_debugger(cdb=cdb, exe=exe)
        sym_paths = list(sym or []) or [os.path.dirname(exe)]
        opts = core.Options(cdb=debugger, sym=sym_paths, debug_heap=debug_heap,
                            source_path=source_path)
        argv = core.launch_argv(opts, exe, app_args=args)
        self.opts = opts
        self.mode = "launch"
        self.exe = exe
        self.pid = None
        self.dump = None
        self.arch = arch
        self.bits = bits
        self.wow64 = wow64
        self.debugger = debugger
        banner = self._boot(argv, os.path.dirname(exe), opts.env(), timeout,
                            interrupt_on_timeout)
        mods = [_basename_reload(exe)]
        for mod in (reload or []):
            if mod and mod not in mods:
                mods.append(mod)
        self._after_start(mods)
        self.pid = self.session.target_pid()
        st = self.status()
        st["banner"] = report.clip(banner, 400)
        return st

    def attach(self, pid=None, name=None, sym=None, cdb=None, timeout=60,
               noninvasive=False, interrupt_on_timeout=True):
        if not pid and name:
            pid = core.pid_by_name(name)
            if not pid:
                raise DebugError("not_found", "找不到进程：%s" % name)
        if not pid:
            raise DebugError("bad_args", "attach 需要 pid 或 name")
        pid = int(pid)
        debugger, bits, arch, wow64 = resolve_debugger(cdb=cdb, pid=pid)
        image = core.process_image(pid)
        sym_paths = list(sym or [])
        if image and not sym_paths:
            sym_paths = [os.path.dirname(image)]
        opts = core.Options(cdb=debugger, sym=sym_paths)
        argv = core.attach_argv(opts, pid, noninvasive=noninvasive)
        self.opts = opts
        self.mode = "attach"
        self.exe = image
        self.pid = pid
        self.dump = None
        self.arch = arch
        self.bits = bits
        self.wow64 = wow64
        self.debugger = debugger
        self._boot(argv, None, opts.env(), timeout, interrupt_on_timeout)
        mods = []
        if image:
            mods.append(_basename_reload(image))
        self._after_start(mods)
        self._at_start = False
        return self.status()

    def open_dump(self, path, sym=None, cdb=None, timeout=60, source_path=None):
        _check_file(path, "dump")
        path = os.path.abspath(path)
        debugger, bits, arch, wow64 = resolve_debugger(cdb=cdb, dump=path)
        opts = core.Options(cdb=debugger, sym=list(sym or []),
                            source_path=source_path)
        argv = core.replay_argv(opts, path)
        self.opts = opts
        self.mode = "dump"
        self.exe = None
        self.pid = None
        self.dump = path
        self.arch = arch
        self.bits = bits
        self.wow64 = wow64
        self.debugger = debugger
        self._boot(argv, None, opts.env(), timeout, False)
        try:
            self._send(".ecxr")
        except DebugError:
            pass
        self._at_start = False
        return self.status()

    def close(self, kill=True):
        if not self.session:
            return _ok(closed=True, had_session=False)
        quit_cmd = "q" if (kill or self.mode != "attach") else "qd"
        try:
            self.session.close(quit_cmd)
        except Exception:
            pass
        self.session = None
        self._exited = True
        self._at_start = False
        return _ok(closed=True, had_session=True)

    def reload(self, modules=None):
        self._require_stopped()
        mods = list(modules or [])
        if self.exe:
            base = _basename_reload(self.exe)
            if base not in mods:
                mods.insert(0, base)
        loaded = []
        for mod in mods:
            out = self._send(".reload /f %s" % mod)
            loaded.append({"module": mod, "output": report.clip(out, 200)})
        return _ok(reloaded=loaded, modules=self.modules()["modules"])

    def _ensure_context_for_ba(self):
        if self.mode == "launch" and self._at_start:
            self._send("bp $exentry")
            self._send("g", timeout=max(self._timeout, 30))
            self._at_start = False

    def _line_location(self, location):
        loc = location.strip()
        if loc.startswith("`") and loc.endswith("`"):
            return loc
        if ":" in loc and not loc.lower().startswith(("0x",)) and "!" not in loc:
            # file.cpp:12 或 绝对路径:12
            return "`%s`" % loc
        return loc

    def _condition_cmd(self, condition):
        cond = (condition or "").strip()
        if not cond:
            return ""
        if cond.startswith(".if"):
            return cond
        return ".if (@@(%s)) {} .else {gc}" % cond

    def set_breakpoint(self, location=None, condition=None, data=None,
                       pass_count=None, reload=None):
        self._require()
        if reload:
            self.reload(reload)
        if data:
            self._ensure_context_for_ba()
            spec = data.strip()
            out = self._send("ba %s" % spec)
            if "deferred" in out.lower() or report._looks_bad(out):
                raise DebugError("breakpoint_failed", report.clip(out, 200),
                                 {"output": out})
            return _ok(kind="data", spec=spec, breakpoints=self.list_breakpoints()["breakpoints"],
                       output=report.clip(out, 200))
        if not location:
            raise DebugError("bad_args", "debug_break 需要 location 或 data")
        loc = self._line_location(location)
        if loc.startswith("`") and self.exe:
            # 行断点必须先加载符号
            self.reload([_basename_reload(self.exe)] + list(reload or []))
        cmd = "bp %s" % loc
        if pass_count:
            cmd += " 0n%d" % int(pass_count)
        on_hit = self._condition_cmd(condition)
        if on_hit:
            cmd += ' "%s"' % on_hit.replace('"', r'\"')
        out = self._send(cmd)
        deferred = "adding deferred bp" in out or "deferred" in out.lower()
        if report._looks_bad(out) and "breakpoint" not in out.lower():
            raise DebugError("breakpoint_failed", report.clip(out, 200),
                             {"output": out, "deferred": deferred})
        result = _ok(kind="code", location=loc, deferred=deferred,
                     breakpoints=self.list_breakpoints()["breakpoints"],
                     output=report.clip(out, 200))
        if deferred:
            result["warning"] = "断点是 deferred 的，源码行断点请先 reload 对应模块"
        return result

    def list_breakpoints(self):
        self._require()
        out = self._send("bl")
        rows = []
        for line in out.splitlines():
            m = re.match(
                r"\s*(\d+)\s+([ed])\s+([0-9a-fA-F`]+)\s+\w+\s+\w+\s+(.*)$",
                line)
            if not m:
                m = re.match(r"\s*(\d+)\s+([ed])\s+(.*)$", line)
                if not m:
                    continue
                rows.append({"id": int(m.group(1)),
                             "enabled": m.group(2) == "e",
                             "text": m.group(3).strip()})
                continue
            rows.append({"id": int(m.group(1)),
                         "enabled": m.group(2) == "e",
                         "address": canon_or_raw(m.group(3)),
                         "text": m.group(4).strip()})
        return _ok(breakpoints=rows, raw=out)

    def clear_breakpoint(self, bp_id=None):
        self._require()
        cmd = "bc %s" % ("*" if bp_id is None else int(bp_id))
        out = self._send(cmd)
        return _ok(cleared=bp_id if bp_id is not None else "*",
                   breakpoints=self.list_breakpoints()["breakpoints"],
                   output=report.clip(out, 120))

    def _is_breakin_symbol(self, symbol):
        low = (symbol or "").lower()
        return "dbgbreakpoint" in low or "dbguiremotebreakin" in low

    def _looks_interrupted(self, text):
        low = (text or "").lower()
        if "已中断" in (text or ""):
            return True
        if "dbguiremotebreakin" in low:
            return True
        # DbgBreakPoint 含子串 breakpoint，不能当成用户断点。
        if "dbgbreakpoint" in low and "breakpoint" not in low.replace("dbgbreakpoint", ""):
            return "break instruction" in low or "80000003" in low
        return False

    def _recover_interrupt_context(self):
        """DebugBreakProcess 会把当前线程切到注入线程，切回目标自己的线程。"""
        try:
            frames = report.parse_frames(self._send("kn 0n1"))
        except DebugError:
            frames = []
        top = ""
        if frames:
            top = frames[0].get("text") or frames[0].get("symbol") or ""
        if not self._is_breakin_symbol(top):
            return False
        try:
            listing = self._send("~")
        except DebugError:
            return False
        indices = []
        for line in listing.splitlines():
            m = re.match(r"^[.#\s]*(\d+)\s+Id:", line)
            if m:
                indices.append(int(m.group(1)))
        target = ""
        if self.exe:
            target = os.path.splitext(os.path.basename(self.exe))[0].lower()
        chosen = None
        fallback = None
        order = [0] + [i for i in indices if i != 0]
        for idx in order:
            try:
                self.select_thread(idx)
                frames = report.parse_frames(self._send("kn 0n12"))
            except DebugError:
                continue
            top = ""
            if frames:
                top = frames[0].get("text") or frames[0].get("symbol") or ""
            if self._is_breakin_symbol(top):
                continue
            blob = " ".join(
                ((f.get("text") or "") + " " + (f.get("symbol") or ""))
                for f in frames).lower()
            if fallback is None:
                fallback = idx
            if target and target in blob:
                chosen = idx
                break
        pick = chosen if chosen is not None else fallback
        if pick is None:
            return False
        try:
            self.select_thread(pick)
            self.select_frame(0)
        except DebugError:
            return False
        return True

    def _stop_reason(self, output):
        text = output or ""
        low = text.lower()
        reason = "unknown"
        if self._looks_interrupted(text):
            reason = "interrupt"
        elif re.search(r"breakpoint\s+\d+\s+hit", low) or (
                "breakpoint" in low.replace("dbgbreakpoint", "")):
            reason = "breakpoint"
        elif "access violation" in low or "c0000005" in low:
            reason = "exception"
        elif "single step" in low or "trace" in low:
            reason = "step"
        elif not self.session or not self.session.alive():
            reason = "exited"
        elif self.session and self.session.alive():
            reason = "break"
        exc = report.parse_exception(text)
        if not exc.get("code") and reason in ("unknown", "break", "exception"):
            try:
                exc = report.parse_exception(self._send(".exr -1"))
            except DebugError:
                exc = {}
        if exc.get("code") and exc.get("code") not in ("80000003", "0x80000003"):
            if reason == "unknown":
                reason = "exception"
        frames = report.parse_frames(text)
        if not frames and reason != "interrupt":
            try:
                frames = report.parse_frames(self._send("kn 0n1"))
            except DebugError:
                frames = []
        top = frames[0] if frames else {}
        return {
            "reason": reason,
            "location": {
                "symbol": top.get("text") or top.get("symbol") or "",
                "file": top.get("file") or "",
                "line": top.get("line"),
            },
            "exception": exc,
            "output": report.clip(text, 400),
        }

    def _finish_stop(self, out):
        self._running = False
        self._at_start = False
        if not self.session.alive():
            self._exited = True
            return _ok(stopped=False, exited=True, running=False, reason="exited",
                       output=report.clip(out, 400))
        stop = self._stop_reason(out)
        recovered = False
        if stop.get("reason") == "interrupt" or self._is_breakin_symbol(
                (stop.get("location") or {}).get("symbol")):
            recovered = self._recover_interrupt_context()
            if recovered:
                try:
                    frames = report.parse_frames(self._send("kn 0n1"))
                except DebugError:
                    frames = []
                top = frames[0] if frames else {}
                stop["location"] = {
                    "symbol": top.get("text") or top.get("symbol") or "",
                    "file": top.get("file") or "",
                    "line": top.get("line"),
                }
                stop["reason"] = "interrupt"
        stop.update({"ok": True, "stopped": True, "exited": False,
                     "running": False, "thread_recovered": recovered})
        return stop

    def cont(self, timeout=None, wait=True):
        self._require()
        if self.mode == "dump":
            raise DebugError("dump_session", "dump 会话不能 continue")
        if self._running:
            if wait:
                return self.wait(timeout=timeout)
            return _ok(running=True, stopped=False, reason="running")
        if not wait:
            try:
                self.session.send_async("g")
            except Exception as exc:
                self._exited = True
                raise DebugError("session_ended", str(exc))
            self._running = True
            self._at_start = False
            return _ok(running=True, stopped=False, reason="running")
        try:
            out = self._send("g", timeout=timeout or self._timeout)
        except DebugError as exc:
            if exc.code == "session_ended":
                self._exited = True
                return _ok(stopped=False, exited=True, running=False, reason="exited",
                           output=report.clip(self._last_output, 400))
            raise
        return self._finish_stop(out)

    def wait(self, timeout=None):
        self._require()
        if not self._running:
            st = self.status()
            st.update({"stopped": True, "running": False})
            return st
        try:
            out = self.session.wait_prompt(timeout or self._timeout, "g")
        except TimeoutError:
            raise DebugError("timeout", "等待 cdb 输出超时：g")
        except Exception as exc:
            self._exited = True
            self._running = False
            raise DebugError("session_ended", str(exc))
        self._last_output = out
        return self._finish_stop(out)

    def step(self, mode="over", count=1):
        self._require()
        if self.mode == "dump":
            raise DebugError("dump_session", "dump 会话不能 step")
        cmd = {"over": "p", "into": "t", "out": "gu"}.get(mode)
        if not cmd:
            raise DebugError("bad_args", "step mode 只能是 over / into / out")
        self._send("l+t")
        last = ""
        n = max(1, int(count or 1))
        for _ in range(n):
            try:
                last = self._send(cmd)
            except DebugError as exc:
                if exc.code == "session_ended":
                    self._exited = True
                    return _ok(stopped=False, exited=True, reason="exited")
                raise
            if not self.session.alive():
                self._exited = True
                return _ok(stopped=False, exited=True, reason="exited",
                           output=report.clip(last, 400))
        stop = self._stop_reason(last)
        stop.update({"ok": True, "stopped": True, "exited": False, "mode": mode,
                     "count": n})
        return stop

    def interrupt(self):
        self._require()
        if self._running:
            if not self.session.interrupt():
                raise DebugError("interrupt_failed", "无法打断目标进程")
            try:
                out = self.session.wait_prompt(15, "g")
            except Exception as exc:
                raise DebugError("interrupt_failed", str(exc))
            self._last_output = out
            stop = self._finish_stop(out)
            stop["reason"] = "interrupt"
            return stop
        if not self.session.interrupt():
            raise DebugError("interrupt_failed", "无法打断目标进程")
        try:
            self._send("~")
        except DebugError:
            pass
        recovered = self._recover_interrupt_context()
        st = self.status()
        st["reason"] = "interrupt"
        st["thread_recovered"] = recovered
        return st

    def select_thread(self, thread):
        self._require()
        out = self._send("~%ds" % int(thread))
        return _ok(thread=int(thread), output=report.clip(out, 200))

    def select_frame(self, frame):
        self._require()
        out = self._send(".frame 0n%d" % int(frame))
        return _ok(frame=int(frame), output=report.clip(out, 200))

    def stack(self, max_frames=12, thread=None, frame=None):
        self._require()
        if thread is not None:
            self.select_thread(thread)
        walk = max(int(max_frames or 12), 12)
        frames = report.parse_frames(self._send("kn 0n%d" % max(walk, 32)))
        if frame is not None:
            self.select_frame(frame)
        return _ok(frame_total=len(frames),
                   frames=frames[:int(max_frames or 12)],
                   truncated=len(frames) > int(max_frames or 12))

    def threads(self, max_threads=32):
        self._require()
        listing = self._send("~")
        stacks = self._send("~*k 2")
        rows = report.parse_threads(listing)
        tops = {t.get("id"): t.get("top") for t in report.parse_threads(stacks)}
        if not rows:
            rows = report.parse_threads(stacks)
        for row in rows:
            if not row.get("top"):
                row["top"] = tops.get(row.get("id") or "", "")
        n = int(max_threads or 32)
        return _ok(thread_total=len(rows), threads=rows[:n],
                   truncated=len(rows) > n)

    def locals(self, thread=None, frame=None):
        self._require()
        if thread is not None:
            self.select_thread(thread)
        if frame is not None:
            self.select_frame(frame)
        rows = report.parse_locals(self._send("dv /t /v"))
        return _ok(locals=rows)

    def eval(self, expr=None, exprs=None):
        self._require_stopped()
        items = []
        if exprs:
            items = [str(x).strip() for x in exprs if str(x).strip()]
        elif expr:
            items = [str(expr).strip()]
        if not items:
            raise DebugError("bad_args", "表达式为空")
        values = []
        for one in items:
            item = report.eval_watch(self.session, one, 200, 24, 3)
            if item.get("error"):
                values.append({"ok": False, "expr": one,
                               "error": {"code": "eval_failed",
                                         "message": item["error"]}})
            else:
                values.append({"ok": True, "expr": one,
                               "type": item.get("type") or "",
                               "value": item.get("value") or "",
                               "expand": item.get("expand") or ""})
        if len(values) == 1 and not exprs:
            one = values[0]
            if not one.get("ok"):
                return {"ok": False, "error": one["error"], "expr": one["expr"]}
            return _ok(expr=one["expr"], type=one["type"],
                       value=one["value"], expand=one["expand"])
        failed = [v for v in values if not v.get("ok")]
        return _ok(values=values, failed=len(failed))

    def inspect(self, expr, depth=3, max_items=24, offset=0):
        self._require_stopped()
        node = inspect_mod.inspect(self.session, expr, depth=depth,
                                   max_items=max_items, offset=offset)
        if node.get("kind") == "error":
            return {"ok": False, "error": {"code": "inspect_failed",
                                           "message": node.get("error") or "展开失败"},
                    "expr": expr, "node": node}
        return _ok(expr=expr, node=node)

    def memory(self, address, size=64):
        self._require()
        addr = str(address).strip()
        n = max(1, min(int(size or 64), 4096))
        out = self._send("db %s L0x%x" % (addr, n))
        if report._looks_bad(out):
            raise DebugError("memory_failed", report.clip(out, 200))
        return _ok(address=addr, size=n, dump=out)

    def modules(self, max_modules=64):
        self._require()
        rows = report.parse_modules(self._send("lm"))
        n = int(max_modules or 64)
        unmatched = [m for m in rows if m.get("state") in
                     ("no symbols", "deferred", "")]
        return _ok(module_total=len(rows), modules=rows[:n],
                   truncated=len(rows) > n,
                   symbols_ok=not any(m.get("state") == "no symbols" for m in rows),
                   unloaded=[m["name"] for m in unmatched[:12]])

    def status(self):
        if not self.session or not self.session.alive():
            return _ok(alive=False, exited=True, running=False, mode=self.mode,
                       exe=self.exe, pid=self.pid, dump=self.dump,
                       debugger=self.debugger, arch=self.arch)
        if self._running:
            return _ok(alive=True, exited=False, running=True, stopped=False,
                       mode=self.mode, exe=self.exe,
                       pid=self.pid or (self.session.target_pid()
                                        if self.session else None),
                       dump=self.dump, debugger=self.debugger, arch=self.arch,
                       bits=self.bits, wow64=self.wow64, at_start=False)
        frames = []
        try:
            frames = report.parse_frames(self._send("kn 0n1"))
        except DebugError:
            pass
        top = frames[0] if frames else {}
        thread = None
        try:
            t = self._send("~")
            m = re.search(r"^\.\s*(\d+)\s+Id:", t, re.M)
            if m:
                thread = int(m.group(1))
        except DebugError:
            pass
        frame = 0
        try:
            f = self._send(".frame")
            m = re.search(r"0n?(\d+)", f)
            if m:
                frame = int(m.group(1))
        except DebugError:
            pass
        mods = []
        symbols_ok = None
        try:
            mods = report.parse_modules(self._send("lm"))
            if self.exe:
                base = os.path.splitext(os.path.basename(self.exe))[0].lower()
                hit = [m for m in mods if m.get("name", "").lower() == base]
                if hit:
                    symbols_ok = "private pdb" in (hit[0].get("state") or "")
        except DebugError:
            pass
        return _ok(alive=True, exited=False, running=False, stopped=True,
                   mode=self.mode, exe=self.exe,
                   pid=self.pid or (self.session.target_pid()
                                    if self.session else None),
                   dump=self.dump, debugger=self.debugger, arch=self.arch,
                   bits=self.bits, wow64=self.wow64, thread=thread, frame=frame,
                   location={"symbol": top.get("text") or "",
                             "file": top.get("file") or "",
                             "line": top.get("line")},
                   symbols_ok=symbols_ok, at_start=self._at_start)

    def snapshot(self, max_frames=8):
        self._require_stopped()
        st = self.status()
        st["stack"] = self.stack(max_frames=max_frames).get("frames") or []
        st["locals"] = self.locals().get("locals") or []
        return st

    def raw(self, command):
        """窄逃生口：只允许只读/查看类命令。"""
        self._require()
        cmd = (command or "").strip()
        if not cmd:
            raise DebugError("bad_args", "命令为空")
        head = cmd.split()[0].lower()
        allowed = {
            "r", "k", "kb", "kv", "kp", "kn", "dv", "dx", "dt", "da", "du",
            "db", "dd", "dq", "lm", "x", "ln", "bl", "sx", "~", "|",
            ".exr", ".ecxr", ".frame", ".reload", ".sympath", ".srcpath",
            "!runaway",
        }
        if head not in allowed and not cmd.startswith(("??", "?", "~", "|", ".")):
            raise DebugError("raw_denied",
                             "主路径请用结构化工具；这条命令不在逃生口白名单里：%s" % head)
        if any(tok in cmd.lower() for tok in (".shell", ".create", ".kill",
                                              "eb ", "ew ", "ed ", "eq ",
                                              "ezu", "eza")):
            raise DebugError("raw_denied", "逃生口不允许改内存或执行 shell")
        out = self._send(cmd)
        return _ok(command=cmd, output=out)


def canon_or_raw(text):
    addr = inspect_mod.canon_addr(text)
    return addr or text
