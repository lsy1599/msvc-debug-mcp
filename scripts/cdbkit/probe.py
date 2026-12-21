"""JSON 任务文件：一次启动，多个断点、多组表达式，输出 JSON。

任务格式：
{
  "exe": "build/bin/DEBUG/LabelDesigner.exe",
  "sym": ["build/bin/DEBUG"],
  "args": ["-functions"],
  "debug_heap": false,
  "timeout_s": 60,
  "reload": ["Framework.dll"],
  "stops": [
    {"bp": "LabelDesigner!LabelDesigner::closeEvent",
     "exprs": ["this", "@$tid", "?? this"],
     "hits": 1, "continue": false}
  ]
}

输出：
{"stops": [{"bp": "...", "hits": [{"values": {"expr": "输出"}}], "error": null}]}
"""

import json
import os

from . import core


def _looks_bad(text):
    """cdb 的表达式错误只有这几种形状，用来决定要不要退回原样命令。"""
    head = (text or "").lstrip()
    return (head.startswith(("^", "Couldn't", "No symbol", "Bad ", "syntax"))
            or " error in '" in head
            or "\n error in '" in head)


def _eval_one(session, expr):
    """先当表达式求值；不像表达式就直接当命令发（兼容 dt/x 这类）。"""
    text = expr.strip()
    if not text:
        return "<empty>"
    if text.startswith(("?", "!", ".", "~", "|")):
        return session.send(text)
    out = session.send("?? " + text)
    if _looks_bad(out):
        out = session.send(text)
    return out


def _collect(session, exprs):
    values = {}
    for expr in exprs:
        try:
            values[expr] = _eval_one(session, expr)
        except Exception as exc:          # 单条表达式失败不影响其余
            values[expr] = "<error: %s>" % exc
    return values


def run_job(job, cdb=None):
    exe = job.get("exe")
    if not exe:
        raise ValueError("任务缺少 exe")
    exe = os.path.abspath(exe)
    if not os.path.isfile(exe):
        raise ValueError("找不到 exe: %s" % exe)

    arch = core.target_arch(exe=exe)
    if arch == "arm64":
        raise ValueError("ARM64 目标没有对应调试器，本 skill 不支持")

    explicit = cdb or job.get("cdb")
    opts = core.Options(
        cdb=explicit,
        sym=job.get("sym") or [os.path.dirname(exe)],
        debug_heap=bool(job.get("debug_heap", False)),
        source_path=job.get("source_path"),
        image_path=job.get("image_path"),
        sym_server=job.get("sym_server"),
    )
    bits = 32 if arch == "x86" else (64 if arch == "x64" else None)
    if explicit:
        if bits == 64 and core.cdb_bits(explicit) == 32:
            raise ValueError("32 位调试器不能调 64 位目标：%s" % explicit)
        opts.cdb = explicit
    else:
        opts.cdb = core.cdb_for_bits(bits, opts.cdb)
    wow64 = (bits == 32 and core.cdb_bits(opts.cdb) == 64)
    argv = core.launch_argv(opts, exe, app_args=job.get("args"))
    timeout = float(job.get("timeout_s", 60))
    session = core.Session(argv, workdir=os.path.dirname(exe),
                           env=opts.env(), timeout=timeout)
    result = {"exe": exe, "debugger": opts.cdb, "stops": []}
    try:
        session.sync()
        if wow64:
            try:
                session.send("sxd 4000001f")   # WOW64 模式下的首次断点
            except Exception:
                pass
        reload_mods = [os.path.basename(exe)]
        for mod in (job.get("reload") or []):
            if mod and mod not in reload_mods:
                reload_mods.append(mod)
        for mod in reload_mods:
            try:
                session.send(".reload /f %s" % mod)
            except Exception:
                pass
        for stop in job.get("stops", []):
            entry = {"bp": stop.get("bp"), "hits": [], "error": None}
            result["stops"].append(entry)
            spec = stop.get("bp")
            if not spec:
                entry["error"] = "断点为空"
                continue
            try:
                session.send("bp %s" % spec)
            except Exception as exc:
                entry["error"] = "设置断点失败: %s" % exc
                continue
            wants = max(1, int(stop.get("hits", 1)))
            keep_going = bool(stop.get("continue", False))
            for _ in range(wants):
                try:
                    out = session.send("g")
                except Exception as exc:
                    entry["error"] = "继续运行失败: %s" % exc
                    break
                if "Breakpoint" not in out:
                    entry["note"] = "未命中断点（目标可能已退出）"
                    entry["last_output"] = out[-2000:]
                    break
                hit = {"values": _collect(session, stop.get("exprs", []))}
                for cmd in (stop.get("cmds") or []):
                    hit["values"][cmd] = _eval_one(session, cmd)
                if stop.get("capture_raw"):
                    hit["raw"] = session.send("kn 12")
                entry["hits"].append(hit)
            if keep_going and not entry.get("error") and not entry.get("note"):
                try:
                    session.send("g")
                except Exception:
                    pass
        try:
            session.send("bc *")
        except Exception:
            pass                       # 目标已经退出时清断点会失败，不影响结果
    finally:
        try:
            session.close("q")
        except Exception:
            pass
    return result


def load_job(path):
    # Windows 记事本/PowerShell 常写出 BOM，这里一并接受
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)
