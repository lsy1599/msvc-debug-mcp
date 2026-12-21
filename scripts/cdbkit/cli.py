"""命令行入口：子命令 + 旧写法兼容。

  run      启动 exe 并执行命令
  session  持久会话（边跑边加断点）
  probe    JSON 任务 → 一次启动采集多组值
  crash    崩溃取证：g + .exr -1 + kn + dv（可选存 dump）
  attach   附加到进程
  dump     抓 dump
  replay   打开 dump 回看
  hang     卡死快照
  symbols  符号体检（lm / symchk）
  version  打印 cdb 路径与版本
  selftest 内置自检
  cdb      原样透传给 cdb（逃生口）
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time

from . import core, probe, report

SUBCOMMANDS = ("run", "session", "probe", "crash", "report", "step",
               "attach", "dump", "replay", "hang", "symbols", "version",
               "selftest", "cdb")


def _err(msg):
    sys.stderr.write("cdbg: %s\n" % msg)


def _print(cdb_path, output, mode):
    _err("%s (%s)" % (cdb_path, mode))
    sys.stdout.write(output)
    if not output.endswith("\n"):
        sys.stdout.write("\n")


def _with_exe_sym(opts, exe):
    # 保证 _NT_SYMBOL_PATH 至少是本地目录，避免 cdb 去试 srv*（离线会卡、还会写本地缓存）
    if exe and not opts.sym:
        opts.sym = [os.path.dirname(os.path.abspath(exe))]
    return opts


def _opts(a):
    return core.Options(
        cdb=getattr(a, "cdb", None),
        sym=getattr(a, "sym", None) or [],
        lines=not getattr(a, "no_lines", False),
        debug_heap=getattr(a, "debug_heap", False),
        log=getattr(a, "log", None),
        evaluator=getattr(a, "eval", None),
        image_path=getattr(a, "image_path", None),
        source_path=getattr(a, "source_path", None),
        verbose=getattr(a, "verbose", False),
        sym_verbose=getattr(a, "sym_verbose", False),
        child=getattr(a, "child", False),
        break_on_start=getattr(a, "break_on_start", False),
        sym_server=getattr(a, "sym_server", None),
    )


WOW64_NOISE = "sxd 4000001f"   # x86 目标在 x64 cdb 下的首次断点，静默掉


WOW64_HINT = ("x64 cdb 调试 32 位目标是 WOW64 模式：--ba 会停在 wow64cpu，"
              "抓出来的 dump 会被标成 AMD64；需要这些能力就改用 cdb-x86")


def _resolve_cdb(a, opts, exe=None, pid=None, dump=None):
    """按目标架构挑调试器；返回 (bits, ok)。

    - 显式 --cdb 优先；32 位调试器碰 64 位目标直接报错
    - 默认 x86 目标用 cdb-x86，其余用自带 cdb-x64
    - ARM64 没有对应调试器，直接拒绝
    """
    arch = core.target_arch(exe=exe, pid=pid, dump=dump)
    if arch == "arm64":
        _err("ARM64 目标没有对应调试器，本 skill 不支持")
        return None, False
    bits = 32 if arch == "x86" else (64 if arch == "x64" else None)
    explicit = getattr(a, "cdb", None)
    if explicit:
        if bits == 64 and core.cdb_bits(explicit) == 32:
            _err("32 位调试器不能调 64 位目标：%s\n"
                 "去掉 --cdb（工具会按目标自动选），或换成 cdb-x64" % explicit)
            return bits, False
        opts.cdb = explicit
        return bits, True
    if bits == 32:
        alt = core.find_x86_cdb()
        if alt:
            opts.cdb = alt
        else:
            _err("提示：找不到 32 位 cdb，退回 x64 cdb 的 WOW64 模式")
    return bits, True


def _quote_cdb_path(path):
    """cdb 内部命令里的路径：含空格就加引号。"""
    path = os.path.abspath(path)
    if any(ch in path for ch in ' \t"'):
        return '"%s"' % path.replace('"', r'\"')
    return path


def _wow64(opts, bits):
    """是不是在用 WOW64 模式（x64 调试器 + 32 位目标）。"""
    return bits == 32 and core.cdb_bits(opts.cdb) == 64


def _check_exe(path, label="可执行文件"):
    """路径不存在就直接报错，别让 Popen 用不存在的 cwd 抛栈。"""
    if path and not os.path.isfile(path):
        _err("找不到%s：%s" % (label, path))
        return False
    if path and len(os.path.abspath(path)) > 258:
        _err("路径过长（%d 字符，Windows/cdb 限制 260）：%s\n"
             "用 subst 映射一个短盘符，或把文件挪到短路径再调"
             % (len(os.path.abspath(path)), path))
        return False
    return True


def _warn_deferred(out, a):
    """cdb 对未加载模块的行断点会记成 deferred，之后不再重试，必须提示。"""
    if "adding deferred bp" not in out:
        return
    if getattr(a, "reload", None):
        return
    _err("断点是 deferred 的（模块还没加载），很可能永不命中；"
         "DLL 里的源码行断点请加 --reload <dll>")


def _reload_cmds(a, exe):
    """exe 自己 + --reload 指定的 DLL，都要在断点之前强制加载符号。"""
    cmds = []
    if exe:
        cmds.append(".reload /f %s" % os.path.basename(exe))
    for mod in (getattr(a, "reload", None) or []):
        cmds.append(".reload /f %s" % mod)
    return cmds


def _sxe_prefix(a):
    return ["sxe %s" % ev for ev in (getattr(a, "sxe", None) or [])]


def _commands_from(a):
    """把 --bp/--on-hit 配对和 --cmd 展开成 cdb 命令列表。"""
    bps = getattr(a, "bp", None) or []
    ons = getattr(a, "on_hit", None) or []
    if ons and len(ons) > len(bps):
        raise SystemExit("--on-hit 比 --bp 多")
    cmds = []
    for i, spec in enumerate(bps):
        pass_n = ""
        passes = getattr(a, "bp_pass", None) or []
        if i < len(passes) and passes[i]:
            pass_n = " %d" % passes[i]
        if i < len(ons):
            cmds.append("bp %s%s %s" % (spec, pass_n, core.quote_cmd(ons[i])))
        else:
            cmds.append("bp %s%s" % (spec, pass_n))
    cmds += list(getattr(a, "cmd", None) or [])
    if not getattr(a, "no_quit", False):
        cmds.append("q")
    return cmds


def cmd_run(a):
    if not _check_exe(a.exe):
        return 2
    if a.script and (a.bp or a.cmd or a.on_hit):
        _err("--script 与 --bp/--cmd/--on-hit 不能同时用（脚本会覆盖命令列表）")
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=a.exe)
    if not ok:
        return 2
    wow = _wow64(opts, bits)
    if wow and (getattr(a, "ba", None) or []):
        _err(WOW64_HINT)
    cmds = ([WOW64_NOISE] if wow else []) + _sxe_prefix(a) + _commands_from(a)
    ba_specs = getattr(a, "ba", None) or []
    if ba_specs:
        # 初始断点处没有线程上下文，ba 会报“hardware breakpoints cannot be set”；
        # 先停在入口，再设数据断点，再继续。
        cmds = (["bp $exentry", "g"] + ["ba %s" % s for s in ba_specs]
                + ["g"] + cmds)
    if not a.script and not a.no_reload:
        # 新版 cdb 不重试 deferred 的源码行断点，先强制加载符号
        cmds = _reload_cmds(a, a.exe) + cmds
    argv = core.launch_argv(opts, a.exe, commands=cmds,
                            app_args=a.app, script=a.script)
    code, out, timed = core.run(argv, os.path.dirname(os.path.abspath(a.exe)),
                                a.timeout, opts.env())
    _warn_deferred(out, a)
    _print(opts.cdb, out, "exe")
    if timed:
        _err("超时（%ss），已终止" % a.timeout)
    return 130 if timed else code


def cmd_crash(a):
    if not _check_exe(a.exe):
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=a.exe)
    if not ok:
        return 2
    wow = _wow64(opts, bits)
    cmds = ([WOW64_NOISE] if wow else []) + _reload_cmds(a, a.exe)
    cmds += _sxe_prefix(a)
    if a.first_chance and not (a.sxe or []):
        cmds.append("sxe av")
    cmds += ["g", ".exr -1", "kn 20", "dv /t"]
    if a.dump:
        cmds.append(".dump /ma %s" % _quote_cdb_path(a.dump))
    cmds.append("q")
    argv = core.launch_argv(opts, a.exe, commands=cmds, app_args=a.app)
    code, out, timed = core.run(argv, os.path.dirname(os.path.abspath(a.exe)),
                                a.timeout, opts.env())
    if getattr(a, "json", False):
        sys.stdout.write(json.dumps({
            "exe": os.path.abspath(a.exe),
            "exception": report.parse_exception(out),
            "stack": report.parse_frames(out),
            "dump": os.path.abspath(a.dump) if a.dump else None,
            "timed_out": timed,
        }, ensure_ascii=False, indent=2) + "\n")
        return 130 if timed else code
    _print(opts.cdb, out, "crash")
    if timed:
        _err("超时（%ss）" % a.timeout)
    if a.dump:
        if os.path.isfile(os.path.abspath(a.dump)):
            _err("dump: %s (%d bytes)" % (os.path.abspath(a.dump),
                                          os.path.getsize(os.path.abspath(a.dump))))
        else:
            _err("dump 没生成：%s" % a.dump)
    return 130 if timed else code


def cmd_session(a):
    if not _check_exe(a.exe):
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=a.exe)
    if not ok:
        return 2
    argv = core.launch_argv(opts, a.exe, app_args=a.app, script=a.script)
    session = core.Session(argv, os.path.dirname(os.path.abspath(a.exe)),
                           opts.env(), timeout=a.timeout,
                           interrupt_on_timeout=getattr(a, "interrupt_on_timeout", False))
    try:
        banner = session.sync()
    except Exception as exc:
        session.close("q")
        _err(str(exc))
        return 2
    if _wow64(opts, bits):
        try:
            session.send(WOW64_NOISE)
        except Exception:
            pass
    if not getattr(a, "script", None):
        for cmd in _reload_cmds(a, a.exe):
            try:
                session.send(cmd)
            except Exception:
                pass
    sys.stdout.write(banner + "\n")
    sys.stdout.flush()
    record = open(a.record, "w", encoding="utf-8") if a.record else None
    if record:
        record.write(banner + "\n")
    interactive = sys.stdin.isatty()
    try:
        while True:
            if interactive:
                sys.stdout.write("(cdb)> ")
                sys.stdout.flush()
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            if line in ("q", "quit", "q!", "exit"):
                break
            try:
                out = session.send(line)
            except TimeoutError:
                _err("等待 cdb 输出超时。若目标程序在读 stdin，它会抢走调试器的"
                     "命令流；改用 run/probe，或给目标喂完输入再来。")
                break
            except Exception as exc:
                _err(str(exc))
                if not session.alive():
                    break
                continue
            sys.stdout.write(out + "\n")
            sys.stdout.flush()
            if record:
                record.write("> " + line + "\n" + out + "\n")
            if not session.alive():
                break
    finally:
        if session.alive():
            try:
                session.send("q")
            except Exception:
                pass
        session.close("q")
        if record:
            record.close()
    return 0


def cmd_probe(a):
    try:
        job = probe.load_job(a.job)
    except (OSError, ValueError) as exc:
        _err(str(exc))
        return 2
    if getattr(a, "sym", None):
        job["sym"] = list(job.get("sym") or []) + list(a.sym)
    # JSON 已有字段优先；CLI 只补任务文件没写的开关
    if "timeout_s" not in job and getattr(a, "timeout", None):
        job["timeout_s"] = a.timeout
    if "debug_heap" not in job and getattr(a, "debug_heap", False):
        job["debug_heap"] = True
    if getattr(a, "reload", None):
        job["reload"] = list(job.get("reload") or []) + list(a.reload)
    if "sym_server" not in job and getattr(a, "sym_server", None):
        job["sym_server"] = a.sym_server
    if "source_path" not in job and getattr(a, "source_path", None):
        job["source_path"] = a.source_path
    if "image_path" not in job and getattr(a, "image_path", None):
        job["image_path"] = a.image_path
    try:
        result = probe.run_job(job, cdb=a.cdb)
    except ValueError as exc:
        _err(str(exc))
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            _err("写不了报告文件：%s" % exc)
            return 2
        _err("结果写入 %s" % a.out)
    sys.stdout.write(text + "\n")
    return 0


def cmd_attach(a):
    if not a.pid and not getattr(a, "name", None):
        _err("要么给 pid，要么给 --name")
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    pid = a.pid
    if not pid and getattr(a, "name", None):
        pid = core.pid_by_name(a.name)
        if not pid:
            _err("找不到进程：%s" % a.name)
            return 2
    bits, ok = _resolve_cdb(a, opts, pid=pid)
    if not ok:
        return 2
    cmds = _sxe_prefix(a) + list(a.cmd or [])
    if not cmds:
        cmds = ["~", "~*k 8", "!runaway"]
    if not cmds[-1].startswith("q"):
        cmds.append("qd")
    if _wow64(opts, bits):
        cmds = [WOW64_NOISE] + cmds
    argv = core.attach_argv(opts, a.pid, cmds, noninvasive=a.noninvasive,
                            name=getattr(a, "name", None))
    code, out, timed = core.run(argv, None, a.timeout, opts.env())
    _print(opts.cdb, out, "pid %s" % (a.pid or a.name))
    return 130 if timed else code


def cmd_dump(a):
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=None if a.pid else a.exe, pid=a.pid)
    if not ok:
        return 2
    if _wow64(opts, bits):
        _err("注意：x64 cdb 抓的 32 位 dump 会被标成 AMD64；"
             "要正确的架构标签就用 cdb-x86（默认会选）")
    kind = "/ma" if a.kind == "full" else "/m"
    out_path = os.path.abspath(a.out)
    dump_cmd = ".dump %s %s" % (kind, _quote_cdb_path(out_path))
    if a.pid:
        argv = core.attach_argv(opts, a.pid, [dump_cmd, ".echo DUMP_DONE", "qd"])
        code, out, timed = core.run(argv, None, a.timeout,
                                    opts.env())
        mode = "pid %s" % a.pid
    else:
        if not a.exe:
            _err("要么给 exe，要么给 --pid")
            return 2
        if not _check_exe(a.exe):
            return 2
        argv = core.launch_argv(opts, a.exe, commands=[dump_cmd, "q"],
                                app_args=a.app)
        code, out, timed = core.run(argv, os.path.dirname(os.path.abspath(a.exe)),
                                    a.timeout, opts.env())
        mode = "exe"
    _print(opts.cdb, out, mode)
    if timed:
        _err("超时（%ss）" % a.timeout)
    if not os.path.isfile(out_path):
        _err("dump 没生成：%s" % out_path)
        return 1
    _err("dump: %s (%d bytes)" % (out_path, os.path.getsize(out_path)))
    return 0


def cmd_replay(a):
    opts = _with_exe_sym(_opts(a), getattr(a, "dump", None))
    bits, ok = _resolve_cdb(a, opts, dump=a.dump)
    if not ok:
        return 2
    if getattr(a, "json", False):
        cmds = [".ecxr", ".exr -1", "kn 0n100", "dv /t /v", "q"]
        argv = core.replay_argv(opts, a.dump, cmds)
        code, out, timed = core.run(argv, None, a.timeout, opts.env())
        sys.stdout.write(json.dumps({
            "dump": os.path.abspath(a.dump),
            "exception": report.parse_exception(out),
            "stack": report.parse_frames(out),
            "timed_out": timed,
        }, ensure_ascii=False, indent=2) + "\n")
        return 130 if timed else code
    cmds = list(a.cmd or []) or ["kn 20", "q"]
    if not cmds[-1].startswith("q"):
        cmds.append("q")
    argv = core.replay_argv(opts, a.dump, cmds)
    code, out, timed = core.run(argv, None, a.timeout, opts.env())
    _print(opts.cdb, out, "dump")
    return 130 if timed else code


def _parse_runaway(text):
    """解析 !runaway 的 User/Kernel 时间表。"""
    mode = None
    rows = {}
    for line in text.splitlines():
        if "User Mode Time" in line:
            mode = "user"; continue
        if "Kernel Mode Time" in line:
            mode = "kernel"; continue
        m = re.match(r"\s*[0-9a-f]+:([0-9a-f]+)\s+(\d+ days? [0-9:.]+)", line, re.I)
        if m and mode:
            rows.setdefault(m.group(1), {})[mode] = m.group(2)
    return [dict(thread=k, **v) for k, v in rows.items()]


def cmd_hang(a):
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, pid=a.pid)
    if not ok:
        return 2
    cmds = ["~", "~*k 8", "!runaway", "qd"]
    argv = core.attach_argv(opts, a.pid, cmds)
    code, out, timed = core.run(argv, None, a.timeout, opts.env())
    if a.json:
        frame_re = re.compile(r"^\s*[0-9a-f`]{8,}\s+[0-9a-f`]{8,}\s+(.+)$")
        threads = []
        current = None
        for line in out.splitlines():
            if "Id:" in line and "Suspend:" in line:
                m_sus = re.search(r"Suspend:\s*(\d+)", line)
                current = {"header": line.strip(),
                           "suspend": int(m_sus.group(1)) if m_sus else None,
                           "frozen": ("Unfrozen" not in line
                                      and "Frozen" in line),
                           "frames": []}
                threads.append(current)
            elif current is not None:
                m = frame_re.match(line)
                if m and len(current["frames"]) < 16:
                    current["frames"].append(m.group(1).strip())
        sys.stdout.write(json.dumps({"pid": a.pid, "threads": threads,
                                     "cpu": _parse_runaway(out)},
                                    ensure_ascii=False, indent=2) + "\n")
    else:
        _print(opts.cdb, out, "pid %s" % a.pid)
    return 130 if timed else code


def _limits(a):
    limits = {}
    if getattr(a, "max_frames", None):
        limits["frames"] = a.max_frames
    if getattr(a, "max_threads", None):
        limits["threads"] = a.max_threads
    if getattr(a, "max_modules", None):
        limits["modules"] = a.max_modules
    if getattr(a, "max_value_chars", None):
        limits["value_chars"] = a.max_value_chars
    return limits


def cmd_report(a):
    if a.exe and not a.dump and not _check_exe(a.exe):
        return 2
    opts = _with_exe_sym(_opts(a), a.dump if a.dump else a.exe)
    bits, ok = _resolve_cdb(a, opts, exe=None if a.dump else a.exe, dump=a.dump)
    if not ok:
        return 2
    if a.exe and not a.dump and _wow64(opts, bits) and (getattr(a, "ba", None) or []):
        _err(WOW64_HINT)
    workdir = None
    if a.dump:
        argv = opts.base_argv() + ["-z", os.path.abspath(a.dump)]
        mode = "dump"
    elif a.exe:
        argv = core.launch_argv(opts, a.exe, app_args=a.app)
        workdir = os.path.dirname(os.path.abspath(a.exe))
        mode = "exe"
    else:
        _err("要么给 exe，要么给 --dump")
        return 2

    session = core.Session(argv, workdir, opts.env(), timeout=a.timeout)
    try:
        try:
            session.sync()
        except Exception as exc:
            _err(str(exc))
            return 2
        if mode == "exe":
            if _wow64(opts, bits):
                try:
                    session.send(WOW64_NOISE)
                except Exception:
                    pass
            for cmd in _reload_cmds(a, a.exe):
                session.send(cmd)
            for ev in (a.sxe or []):
                session.send("sxe %s" % ev)
            ba_specs = getattr(a, "ba", None) or []
            if ba_specs:
                session.send("bp $exentry")
                session.send("g")
                for spec in ba_specs:
                    session.send("ba %s" % spec)
                try:
                    session.send("g")      # 停在第一个写
                except Exception:
                    pass
            else:
                if a.bp:
                    pass_n = ""
                    if getattr(a, "bp_pass", None):
                        pass_n = " %d" % a.bp_pass[0]
                    session.send("bp %s%s" % (a.bp, pass_n))
                try:
                    _warn_deferred(session.send("g"), a)
                except Exception:
                    pass          # 目标跑完退出：拿已停止时的现场
        else:
            try:
                session.send(".ecxr")
            except Exception:
                pass
        thread_sel = getattr(a, "thread", None)
        frame_sel = getattr(a, "frame", None)
        if thread_sel is not None:
            session.send("~%ds" % thread_sel)
        if frame_sel is not None:
            session.send(".frame %d" % frame_sel)
        doc = report.collect(session, a.watch, _limits(a), a.full)
        doc["thread"] = thread_sel
        doc["frame"] = frame_sel
        extra = []
        for cmd in (getattr(a, "cmd", None) or []):
            try:
                extra.append({"cmd": cmd, "out": session.send(cmd)})
            except Exception as exc:
                extra.append({"cmd": cmd, "out": "<error: %s>" % exc})
        if extra:
            doc["extra"] = extra
        if getattr(a, "source", None):
            doc["source"] = report.read_source(doc, a.source)
    finally:
        session.close("q")

    doc["mode"] = mode
    doc["target"] = os.path.abspath(a.dump or a.exe)
    doc["debugger"] = opts.cdb

    fmt = getattr(a, "format", "auto") or "auto"
    if fmt == "auto":
        fmt = "text" if (not a.out and sys.stdout.isatty()) else "md"
    if fmt == "json":
        text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    elif fmt == "text":
        text = report.render_text(doc)
    else:
        text = report.render_markdown(doc)

    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            _err("写不了报告文件：%s" % exc)
            return 2
        sys.stdout.write("%s\n报告已写入 %s（%d 字节）\n"
                         % (report.render_summary(doc), os.path.abspath(a.out),
                            len(text.encode("utf-8"))))
    else:
        sys.stdout.write(text)
    return 0


def cmd_step(a):
    if not _check_exe(a.exe):
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=a.exe)
    if not ok:
        return 2
    workdir = os.path.dirname(os.path.abspath(a.exe))
    argv = core.launch_argv(opts, a.exe, app_args=a.app)
    session = core.Session(argv, workdir, opts.env(), timeout=a.timeout)
    try:
        try:
            session.sync()
        except Exception as exc:
            _err(str(exc))
            return 2
        if _wow64(opts, bits):
            try:
                session.send(WOW64_NOISE)
            except Exception:
                pass
        for cmd in _reload_cmds(a, a.exe):
            session.send(cmd)
        # 源码级单步：cdb 默认汇编单步，l+t 才按源码行走
        session.send("l+t")
        for ev in (a.sxe or []):
            session.send("sxe %s" % ev)
        session.send("bp %s" % a.bp)
        _warn_deferred(session.send("g"), a)
        rows = report.run_steps(session, a.mode, a.steps, a.watch,
                                _limits(a).get("value_chars", 60))
    finally:
        session.close("q")

    if getattr(a, "json", False):
        sys.stdout.write(json.dumps({"exe": os.path.abspath(a.exe), "mode": a.mode,
                                     "steps": rows}, ensure_ascii=False,
                                    indent=2) + "\n")
        return 0
    fmt = getattr(a, "format", "auto") or "auto"
    if fmt == "auto":
        fmt = "text" if (not a.out and sys.stdout.isatty()) else "md"
    if fmt == "text":
        text = report.render_steps_text(rows)
    else:
        text = report.render_steps(rows)
    if a.out:
        try:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text)
        except OSError as exc:
            _err("写不了报告文件：%s" % exc)
            return 2
        sys.stdout.write("%d 步，写入 %s\n" % (len(rows), os.path.abspath(a.out)))
    else:
        sys.stdout.write(text)
    return 0


def cmd_symbols(a):
    if not _check_exe(a.exe):
        return 2
    opts = _with_exe_sym(_opts(a), getattr(a, "exe", None))
    bits, ok = _resolve_cdb(a, opts, exe=a.exe)
    if not ok:
        return 2
    argv = core.launch_argv(opts, a.exe, commands=["lm", "q"])
    code, out, _ = core.run(argv, os.path.dirname(os.path.abspath(a.exe)),
                            a.timeout, opts.env())
    loaded = sum(1 for line in out.splitlines()
                 if "pdb symbols" in line or "export symbols" in line)
    deferred = sum(1 for line in out.splitlines() if "(deferred)" in line)
    _print(opts.cdb, out, "exe")
    _err("符号状态：已加载 %d，deferred %d" % (loaded, deferred))
    if a.symchk:
        root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(core.__file__))))          # skill 根目录
        tool = os.path.join(root, "cdb-x64", "symchk.exe")
        if not os.path.isfile(tool):
            _err("没有 symchk：%s" % tool)
            return 1
        sym = a.sym[0] if a.sym else os.path.dirname(os.path.abspath(a.exe))
        rc = subprocess.call([tool, "/v", os.path.abspath(a.exe), "/s", sym])
        _err("symchk 退出码 %d" % rc)
    return code


def cmd_version(a):
    cands = [a.cdb] if getattr(a, "cdb", None) else [core.find_cdb(),
                                                     core.find_x86_cdb()]
    seen = []
    for cdb in cands:
        if not cdb or cdb in seen or not os.path.isfile(cdb):
            continue
        seen.append(cdb)
        code, out, _ = core.run([cdb, "-version"], None, 20, core.child_env())
        sys.stdout.write("%s\n%s" % (cdb, out))
    if not seen:
        _err("找不到 cdb")
        return 1
    return 0


def _ns(**kw):
    obj = type("Args", (), {})()
    for key, value in kw.items():
        setattr(obj, key, value)
    return obj


def _ok(results, name, ok, detail=""):
    results.append((name, "PASS" if ok else "FAIL", detail))


def _skip(results, name, detail):
    results.append((name, "SKIP", detail))


def cmd_selftest(a):
    results = []
    cdb = a.cdb or core.find_cdb()
    _ok(results, "cdb 定位", bool(cdb) and os.path.isfile(cdb), cdb or "未找到")
    if not cdb or not os.path.isfile(cdb):
        _report(results)
        return 1

    code, out, _ = core.run([cdb, "-version"], None, 20, core.child_env())
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    _ok(results, "cdb -version", "version" in out.lower(), first)

    exe = os.path.abspath(a.exe) if a.exe else None
    if exe and os.path.isfile(exe):
        code, out, _ = core.run(core.launch_argv(core.Options(cdb=cdb, sym=[os.path.dirname(exe)]),
                                                 exe, commands=["? 1+1", "q"]),
                                os.path.dirname(exe), 60, core.child_env())
        _ok(results, "run", "2 =" in out, "? 1+1 → %s" % ("2" if "2 =" in out else "无输出"))
    else:
        _skip(results, "run", "没给 --exe")

    if exe and os.path.isfile(exe):
        opts = core.Options(cdb=cdb, sym=[os.path.dirname(exe)])
        s = core.Session(core.launch_argv(opts, exe), os.path.dirname(exe),
                         core.child_env(), timeout=30)
        try:
            s.sync()
            out = s.send("? 1+1")
            _ok(results, "session", "2 =" in out, "? 1+1 → %s" % ("2" if "2 =" in out else "无输出"))
        except Exception as exc:
            _ok(results, "session", False, str(exc))
        finally:
            s.close("q")
    else:
        _skip(results, "session", "没给 --exe")

    if exe and os.path.isfile(exe):
        stem = os.path.splitext(os.path.basename(exe))[0]
        job = {"exe": exe, "sym": [os.path.dirname(exe)], "timeout_s": 60,
               "stops": [{"bp": "%s!main" % stem, "exprs": ["? 1+1"],
                          "hits": 1, "continue": False}]}
        try:
            res = probe.run_job(job, cdb=cdb)
            hits = res["stops"][0]["hits"] if res.get("stops") else []
            _ok(results, "probe", bool(hits), "命中 %d 次" % len(hits))
        except Exception as exc:
            _ok(results, "probe", False, str(exc))
    else:
        _skip(results, "probe", "没给 --exe")

    if exe and os.path.isfile(exe):
        code, out, _ = core.run(core.launch_argv(
            core.Options(cdb=cdb, sym=[os.path.dirname(exe)]), exe,
            commands=[".reload /f %s" % os.path.basename(exe), "g", ".exr -1", "q"]),
            os.path.dirname(exe), 90, core.child_env())
        _ok(results, "crash", "ExceptionCode" in out or "exception" in out.lower(),
            "拿到异常现场" if "ExceptionCode" in out else "未见异常（目标可能正常退出）")
    else:
        _skip(results, "crash", "没给 --exe")

    if exe and os.path.isfile(exe):
        stem = os.path.splitext(os.path.basename(exe))[0]
        tmp = os.path.join(tempfile.gettempdir(), "cdbg_selftest_report.md")
        if os.path.isfile(tmp):
            os.remove(tmp)
        try:
            cmd_report(_ns(exe=exe, dump=None, bp="%s!main" % stem, watch=["@$tid"],
                           out=tmp, format="md", full=False, max_frames=6,
                           max_threads=3, max_modules=5, max_value_chars=40,
                           app=[], sym=[], cdb=cdb, timeout=90, sxe=[]))
            ok = os.path.isfile(tmp) and os.path.getsize(tmp) > 200
            _ok(results, "report", ok,
                "%d bytes" % (os.path.getsize(tmp) if ok else 0))
        except Exception as exc:
            _ok(results, "report", False, str(exc))
        finally:
            if os.path.isfile(tmp):
                os.remove(tmp)

        try:
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cmd_step(_ns(exe=exe, bp="%s!main" % stem, mode="over", steps=3,
                             watch=[], out=None, json=False, app=[], sym=[],
                             cdb=cdb, timeout=90, sxe=[]))
            _ok(results, "step", "单步跟踪" in buf.getvalue(),
                "%d 字节" % len(buf.getvalue()))
        except Exception as exc:
            _ok(results, "step", False, str(exc))
    else:
        _skip(results, "report", "没给 --exe")
        _skip(results, "step", "没给 --exe")

    # attach / hang / dump / replay 用自带 ping.exe 自造目标（console 无关、活 20 s）
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    child = subprocess.Popen(["ping.exe", "-n", "20", "127.0.0.1"],
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags)
    try:
        time.sleep(0.6)
        code, out, _ = core.run(core.attach_argv(core.Options(cdb=cdb), child.pid,
                                                 ["~", "qd"]), None, 60, core.child_env())
        _ok(results, "attach", "Id:" in out, "线程列表" if "Id:" in out else "无输出")

        code, out, _ = core.run(core.attach_argv(
            core.Options(cdb=cdb), child.pid, ["~", "~*k 5", "!runaway", "qd"]),
            None, 90, core.child_env())
        _ok(results, "hang", "Id:" in out, "线程+栈" if "Id:" in out else "无输出")

        dmp = os.path.join(tempfile.gettempdir(), "cdbg_selftest.dmp")
        if os.path.isfile(dmp):
            os.remove(dmp)
        core.run(core.attach_argv(core.Options(cdb=cdb), child.pid,
                                  [".dump /ma %s" % dmp, "qd"]), None, 90, core.child_env())
        _ok(results, "dump", os.path.isfile(dmp),
            "%d bytes" % os.path.getsize(dmp) if os.path.isfile(dmp) else "未生成")

        if os.path.isfile(dmp):
            code, out, _ = core.run(core.replay_argv(core.Options(cdb=cdb), dmp,
                                                     ["kn 5", "q"]), None, 90, core.child_env())
            _ok(results, "replay", "Call Site" in out or "ntdll!" in out, "栈可读")
            os.remove(dmp)
        else:
            _skip(results, "replay", "dump 未生成")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    if exe and os.path.isfile(exe):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(core.__file__))))
        tool = os.path.join(root, "cdb-x64", "symchk.exe")
        if os.path.isfile(tool):
            rc = subprocess.call([tool, "/v", exe, "/s", os.path.dirname(exe)],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            _ok(results, "symbols/symchk", rc == 0, "退出码 %d" % rc)
        else:
            _skip(results, "symbols/symchk", "没打包 symchk")
    else:
        _skip(results, "symbols/symchk", "没给 --exe")

    _report(results)
    return 0 if all(r[1] != "FAIL" for r in results) else 1


def _report(results):
    width = max(len(r[0]) for r in results) + 2
    for name, status, detail in results:
        sys.stdout.write("%-*s %-5s %s\n" % (width, name, status, detail))


def raw_passthrough(argv):
    """cdb 子命令：完全绕过 argparse，参数原样交给 cdb。"""
    cdb = None
    rest = list(argv)
    if len(rest) >= 2 and rest[0] == "--cdb":
        cdb = rest[1]
        rest = rest[2:]
    cdb = cdb or core.find_cdb()
    _err("%s (raw)" % cdb)
    return subprocess.call([cdb] + rest, env=core.child_env())


def build_parser():
    p = argparse.ArgumentParser(prog="cdbg", description="cdb 的 Python 封装")
    p.add_argument("--cdb", help="cdb.exe 路径")
    sub = p.add_subparsers(dest="sub")

    def common(sp, sym=True):
        if sym:
            sp.add_argument("--sym", action="append", default=[],
                            help="符号目录，可重复")
        sp.add_argument("--debug-heap", action="store_true",
                        help="保留调试堆（默认关闭，慢但能查堆越界）")
        sp.add_argument("--timeout", type=int, default=120, help="超时秒数")
        sp.add_argument("--child", action="store_true", help="-o 连带调试子进程")
        sp.add_argument("--eval", choices=["MASM", "C++"], help="-ee 表达式求值器")
        sp.add_argument("--image-path", help="-i 可执行文件搜索路径")
        sp.add_argument("--source-path", help="-srcpath 源码搜索路径")
        sp.add_argument("--break-on-start", action="store_true", help="-bonc")
        sp.add_argument("--verbose", action="store_true", help="-v")
        sp.add_argument("--sym-verbose", action="store_true", help="-n 符号加载细节")
        sp.add_argument("--no-lines", action="store_true", help="不用 -lines")
        sp.add_argument("--sxe", action="append", default=[],
                        help="前置 sxe 事件，如 av / eh，可重复")
        sp.add_argument("--sym-server", help="符号服务器 URL（默认不访问网络）")
        sp.add_argument("--reload", action="append", default=[],
                        help="断点前强制加载符号的模块（DLL 源码行断点需要），可重复")

    run = sub.add_parser("run", help="启动 exe 并执行命令")
    run.add_argument("exe")
    common(run)
    run.add_argument("--bp", action="append", help="断点位置，可重复")
    run.add_argument("--on-hit", action="append", help="对应断点的命令串")
    run.add_argument("--bp-pass", type=int, action="append",
                     help="对应断点跳过前 N 次命中")
    run.add_argument("--cmd", action="append", help="普通 cdb 命令，可重复")
    run.add_argument("--ba", action="append", help='数据断点，如 "w4 probe!g_sink"')
    run.add_argument("--script", help="-cf 脚本文件")
    run.add_argument("--log", help="日志文件 -logo")
    run.add_argument("--app", action="append", default=[], help="目标程序参数")
    run.add_argument("--no-quit", action="store_true", help="末尾不自动 q")
    run.add_argument("--no-reload", action="store_true",
                     help="不自动 .reload /f（默认会加，保证源码行断点生效）")
    run.set_defaults(func=cmd_run)

    cr = sub.add_parser("crash", help="崩溃取证：g + .exr -1 + kn + dv")
    cr.add_argument("exe")
    common(cr)
    cr.add_argument("--dump", help="顺带 .dump /ma 到该路径")
    cr.add_argument("--first-chance", action="store_true", help="先 sxe av")
    cr.add_argument("--app", action="append", default=[])
    cr.add_argument("--json", action="store_true", help="结构化输出")
    cr.set_defaults(func=cmd_crash)

    ses = sub.add_parser("session", help="持久会话，边跑边加断点")
    ses.add_argument("exe")
    common(ses)
    ses.add_argument("--log")
    ses.add_argument("--script", help="-cf 开局脚本")
    ses.add_argument("--record", help="整段会话落盘")
    ses.add_argument("--app", action="append", default=[])
    ses.add_argument("--interrupt-on-timeout", action="store_true",
                     help="命令超时时打断目标（g 卡在死循环/死锁）")
    ses.set_defaults(func=cmd_session)

    pr = sub.add_parser("probe", help="JSON 任务：一次启动采多组值")
    pr.add_argument("job")
    pr.add_argument("--out", help="结果 JSON 写到这里")
    common(pr)
    pr.set_defaults(func=cmd_probe)

    rep = sub.add_parser("report", help="调试报告：栈/watch/局部/线程/模块")
    rep.add_argument("exe", nargs="?")
    rep.add_argument("--dump", help="从 dump 生成报告")
    rep.add_argument("--bp", help="跑到这个断点再收集")
    rep.add_argument("--watch", action="append", default=[], help="观察表达式，可重复")
    rep.add_argument("--out", help="Markdown/JSON 写到文件（控制台只打摘要）")
    rep.add_argument("--format", choices=["auto", "md", "json", "text"], default="auto",
                      help="auto=终端用对齐表格、重定向用 Markdown")
    rep.add_argument("--full", action="store_true", help="不裁剪、附带寄存器")
    rep.add_argument("--max-frames", type=int)
    rep.add_argument("--max-threads", type=int)
    rep.add_argument("--max-modules", type=int)
    rep.add_argument("--max-value-chars", type=int)
    rep.add_argument("--app", action="append", default=[])
    rep.add_argument("--ba", action="append", help='数据断点，如 "w4 probe!g_sink"')
    rep.add_argument("--cmd", action="append", help="收集前后执行一条命令，输出附在报告里")
    rep.add_argument("--source", type=int, metavar="N", help="附上当前行前后 N 行源码")
    rep.add_argument("--bp-pass", type=int, action="append", help="断点跳过前 N 次命中")
    rep.add_argument("--frame", type=int, help="切到第 N 个栈帧再收集（看调用者的变量）")
    rep.add_argument("--thread", type=int, help="切到第 N 个线程再收集")
    common(rep)
    rep.set_defaults(func=cmd_report)

    stp = sub.add_parser("step", help="单步并记录每步现场")
    stp.add_argument("exe")
    stp.add_argument("--bp", required=True, help="从哪个断点开始单步")
    stp.add_argument("--mode", choices=["over", "into", "out"], default="over",
                     help="over=p(步过) into=t(步入) out=gu(跳出)")
    stp.add_argument("--steps", type=int, default=20)
    stp.add_argument("--watch", action="append", default=[])
    stp.add_argument("--out")
    stp.add_argument("--format", choices=["auto", "md", "text", "json"], default="auto")
    stp.add_argument("--json", action="store_true", help="等同 --format json")
    stp.add_argument("--app", action="append", default=[])
    common(stp)
    stp.set_defaults(func=cmd_step)

    at = sub.add_parser("attach", help="附加到运行中的进程")
    at.add_argument("pid", type=int, nargs="?")
    at.add_argument("--name", help="按进程名附加（cdb -pn）")
    common(at)
    at.add_argument("--cmd", action="append")
    at.add_argument("--noninvasive", action="store_true")
    at.set_defaults(func=cmd_attach)

    du = sub.add_parser("dump", help="抓 dump")
    du.add_argument("exe", nargs="?")
    du.add_argument("--pid", type=int)
    du.add_argument("--out", required=True)
    du.add_argument("--kind", choices=["full", "mini"], default="full")
    du.add_argument("--app", action="append", default=[])
    common(du)
    du.set_defaults(func=cmd_dump)

    rp = sub.add_parser("replay", help="打开 dump 回看")
    rp.add_argument("dump")
    common(rp)
    rp.add_argument("--cmd", action="append")
    rp.add_argument("--json", action="store_true", help="结构化输出")
    rp.set_defaults(func=cmd_replay)

    hg = sub.add_parser("hang", help="卡死快照")
    hg.add_argument("pid", type=int)
    common(hg)
    hg.add_argument("--json", action="store_true")
    hg.set_defaults(func=cmd_hang)

    sy = sub.add_parser("symbols", help="符号体检")
    sy.add_argument("exe")
    common(sy)
    sy.add_argument("--symchk", action="store_true", help="顺带验证 PDB 匹配")
    sy.set_defaults(func=cmd_symbols)

    ver = sub.add_parser("version", help="打印 cdb 路径与版本")
    ver.set_defaults(func=cmd_version, cdb=None)

    st = sub.add_parser("selftest", help="内置自检")
    st.add_argument("--exe", help="用于 exe 相关检查的样本程序")
    st.set_defaults(func=cmd_selftest, cdb=None)

    raw = sub.add_parser("cdb", help="原样透传给 cdb")
    raw.add_argument("rest", nargs=argparse.REMAINDER)
    raw.set_defaults(func=raw_passthrough)

    return p


def legacy(argv):
    """旧写法：cdbg.py <exe> [--sym] [--cdb] [--no-quit] [app...] -- cmd..."""
    if not argv or argv[0] in ("-h", "--help"):
        sys.stderr.write("用法见 python scripts/cdbg.py --help\n"
                         "旧写法：cdbg.py <exe> [--sym 目录] [--no-quit] [--cdb 路径] "
                         "[程序参数...] -- \"命令\" [\"命令\"...]\n")
        return 2
    mode, exe, pid = "exe", None, None
    if argv[0] == "-p":
        if len(argv) < 2:
            return 2
        mode, pid, argv = "pid", argv[1], argv[2:]
    else:
        exe, argv = argv[0], argv[1:]
    sym, cdb, script = [], None, None
    no_quit, cmds, app_args = False, [], []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--sym" and i + 1 < len(argv):
            sym.append(argv[i + 1]); i += 2
        elif a == "--cdb" and i + 1 < len(argv):
            cdb = argv[i + 1]; i += 2
        elif a == "-cf" and i + 1 < len(argv):
            script = argv[i + 1]; i += 2
        elif a == "--no-quit":
            no_quit, i = True, i + 1
        elif a == "--":
            cmds = argv[i + 1:]; break
        else:
            app_args.append(a); i += 1
    if not cmds and not script:
        return 2
    opts = core.Options(cdb=cdb, sym=sym)
    if mode == "pid":
        cmds = cmds + ([] if no_quit or (cmds and cmds[-1].startswith("q")) else ["q"])
        argv = core.attach_argv(opts, pid, cmds)
        workdir = None
    else:
        if not no_quit and not (cmds and cmds[-1].startswith("q")):
            cmds = cmds + ["q"]
        argv = core.launch_argv(opts, exe, commands=cmds, app_args=app_args,
                                script=script)
        workdir = os.path.dirname(os.path.abspath(exe))
    code, out, timed = core.run(argv, workdir, 120, core.child_env())
    _print(opts.cdb, out, mode if mode == "exe" else "pid " + str(pid))
    return code


def main(argv):
    argv = list(argv or [])
    # 顶层 --cdb 允许出现在任何位置：先摘出来再分派，
    # 否则 "cdbg --cdb X version" 会被当成旧写法。
    cdb_path = None
    if "--cdb" in argv:
        idx = argv.index("--cdb")
        if idx + 1 >= len(argv):
            _err("--cdb 后面要跟 cdb.exe 路径")
            return 2
        cdb_path = argv[idx + 1]
        del argv[idx:idx + 2]
    if argv and argv[0] == "cdb":
        return raw_passthrough(argv[1:])
    if argv and argv[0] in ("-h", "--help"):
        build_parser().parse_args(["--help"])
    tail = None
    if argv and argv[0] == "run" and "--" in argv:
        cut = argv.index("--")
        tail, argv = argv[cut + 1:], argv[:cut]
    if argv and argv[0] in SUBCOMMANDS:
        parser = build_parser()
        a = parser.parse_args(argv)
        if tail:
            a.app = list(getattr(a, "app", []) or []) + tail
        if cdb_path and not getattr(a, "cdb", None):
            a.cdb = cdb_path
        return a.func(a)
    if cdb_path:                             # 旧写法自己解析 --cdb
        argv = ["--cdb", cdb_path] + argv
    return legacy(argv)
