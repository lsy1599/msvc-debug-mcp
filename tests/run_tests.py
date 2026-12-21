#!/usr/bin/env python3
"""边界测试：编译探针，跑完整矩阵，输出 PASS/FAIL/SKIP。

用法：
    python tests/run_tests.py            # 全跑
    python tests/run_tests.py --filter crash
    python tests/run_tests.py --no-build # 复用上次编译结果

没有 MSVC 时依赖编译的项标 SKIP；依赖本仓库 exe 的项缺失时也 SKIP。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
CDBG = [sys.executable, str(SKILL / "scripts" / "cdbg.py")]
BUILD = HERE / "build"
PROBE = BUILD / "probe.exe"

_DESIGNER_ROOT = Path(os.environ.get(
    "CDBG_DESIGNER_ROOT", r"C:\workspace\cpp\Designer"))
DESIGNER_BIN = Path(os.environ.get(
    "CDBG_DESIGNER_BIN", str(_DESIGNER_ROOT / "build" / "bin" / "DEBUG")))
LABEL = DESIGNER_BIN / "LabelDesigner.exe"
DOC_OPEN = DESIGNER_BIN / "DocumentOpenTest.exe"
FRAMEWORK_SRC = Path(os.environ.get(
    "CDBG_FRAMEWORK_SRC",
    str(_DESIGNER_ROOT / "Libs" / "Framework" / "document" / "DocumentManager.cpp")))
LABEL_SRC = Path(os.environ.get(
    "CDBG_LABEL_SRC", str(_DESIGNER_ROOT / "LabelDesigner" / "main.cpp")))
DOC_OPEN_SRC = Path(os.environ.get(
    "CDBG_DOC_OPEN_SRC",
    str(_DESIGNER_ROOT / "Tests" / "DocumentOpenTest.cpp")))


class Skip(Exception):
    pass


def run_cdbg(args, timeout=120, stdin_text=None):
    proc = subprocess.run(CDBG + args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          timeout=timeout, input=stdin_text)
    return proc.returncode, proc.stdout, proc.stderr


def leftover(name):
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s" % name],
                         capture_output=True, text=True, errors="replace").stdout
    return name.lower() in out.lower()


# ---------------- 编译 ----------------

def find_vs():
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / \
        "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.exists():
        return None
    proc = subprocess.run([str(vswhere), "-latest", "-products", "*",
                           "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                           "-property", "installationPath"],
                          capture_output=True, text=True)
    path = proc.stdout.strip()
    return Path(path) if path else None


def build_probe(arch="x64"):
    vs = find_vs()
    if not vs:
        raise Skip("没有 MSVC 工具链")
    vcvars = vs / "VC" / "Auxiliary" / "Build" / \
        ("vcvars64.bat" if arch == "x64" else "vcvars32.bat")
    if not vcvars.exists():
        raise Skip("没有 %s" % vcvars.name)
    BUILD.mkdir(exist_ok=True)
    out = BUILD / ("probe.exe" if arch == "x64" else "probe32.exe")
    bat = BUILD / "build.bat"
    bat.write_text(
        "@echo off\r\n"
        'call "%s" >nul 2>&1\r\n'
        'cd /d "%s"\r\n'
        'cl /nologo /utf-8 /Zi /Od /EHsc /W3 "%s" /Fe:"%s" /link /DEBUG\r\n'
        % (vcvars, BUILD, HERE / "probe.cpp", out),
        encoding="utf-8")
    proc = subprocess.run(["cmd", "/c", str(bat)], capture_output=True,
                          text=True, errors="replace", timeout=300)
    if not out.exists():
        tail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-400:]
        raise Skip("编译失败：%s" % tail)
    return out


def ensure_probe():
    src = HERE / "probe.cpp"
    if PROBE.exists() and PROBE.stat().st_mtime >= src.stat().st_mtime:
        return PROBE
    return build_probe()


# ---------------- 断言小工具 ----------------

def need_probe():
    try:
        return ensure_probe()
    except Skip:
        raise
    except Exception as exc:
        raise Skip(str(exc))


def check(cond, detail=""):
    if not cond:
        raise AssertionError(detail or "断言失败")


# ---------------- 测试项 ----------------

def t_exit_clean():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "exit", "--cmd", "g"])
    check("Traceback" not in err, err[-300:])
    check(rc in (0, 1), "rc=%s" % rc)


def t_bad_exe():
    rc, out, err = run_cdbg(["run", r"C:\nope\missing.exe", "--cmd", "g"], timeout=60)
    check("Traceback" not in err, err[-300:])
    check(rc != 0, "坏路径应返回非 0，实际 %s" % rc)


def t_session_bad_exe():
    rc, out, err = run_cdbg(["session", r"C:\nope\missing.exe"], timeout=60, stdin_text="")
    check("Traceback" not in err, err[-400:])
    check(("cdb 在启动阶段" in err or "没进到命令提示符" in err
           or "找不到可执行文件" in err), err[-300:])


def t_crash_av():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-av"], timeout=120)
    check("c0000005" in out.lower(), out[-400:])


def t_crash_throw():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-throw"], timeout=120)
    check("e06d7363" in out.lower(), out[-400:])


def t_crash_abort():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-abort"], timeout=120)
    check("c0000409" in out.lower(), out[-400:])


def t_crash_stack():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-stack"], timeout=180)
    check("c00000fd" in out.lower(), out[-400:])


def t_crash_fpe():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-fpe"], timeout=120)
    check("c0000094" in out.lower(), out[-400:])


def t_timeout_loop():
    exe = need_probe()
    start = time.time()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "loop", "--cmd", "g",
                             "--timeout", "3"], timeout=60)
    elapsed = time.time() - start
    check(elapsed < 20, "超时没生效，耗时 %.1fs" % elapsed)
    check(rc == 130, "超时应返回 130，实际 %s" % rc)
    time.sleep(0.5)
    check(not leftover("probe.exe"), "还有 probe.exe 残留")


def t_deadlock_hang():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "deadlock"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        rc, out, err = run_cdbg(["hang", str(proc.pid), "--json"], timeout=90)
        doc = json.loads(out)
        check(doc["threads"] and len(doc["threads"]) >= 3,
              "线程数 %d" % len(doc["threads"]))
        with_frames = [t for t in doc["threads"] if t["frames"]]
        check(len(with_frames) >= 2, "有栈的线程 %d" % len(with_frames))
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_threads_run():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "threads", "--cmd", "g"], timeout=120)
    check("Traceback" not in err, err[-300:])


def t_deep_report():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "deep", "--app", "300",
                             "--bp", "probe!anchor", "--format", "json"], timeout=180)
    doc = json.loads(out)
    check(doc.get("frame_total", 0) >= 290, "栈只走到 %s 帧" % doc.get("frame_total"))


def t_big_report():
    exe = need_probe()
    start = time.time()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "big", "--app", "50000",
                             "--bp", "probe!anchor", "--watch", "g_big",
                             "--format", "json"], timeout=240)
    elapsed = time.time() - start
    doc = json.loads(out)
    watch = (doc.get("watches") or [{}])[0]
    check(watch.get("expand"), "5 万元素没展开")
    lines = watch["expand"].splitlines()
    check(len(lines) <= 40, "展开行数 %d 未截断" % len(lines))
    check(elapsed < 120, "耗时 %.1fs" % elapsed)


def t_unicode_watch():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe!anchor", "--watch", "g_text",
                             "--format", "json"], timeout=120)
    doc = json.loads(out)
    watch = (doc.get("watches") or [{}])[0]
    check(not watch.get("error"), "含 error 字样的值被误判：%s" % watch.get("error"))
    check("404" in watch.get("value", ""), "值没取到：%s" % watch.get("value"))


def t_prompt_spoof():
    exe = need_probe()
    rc, out, err = run_cdbg(["session", str(exe), "--app", "prompt"],
                            timeout=60,
                            stdin_text="bp probe!anchor\ng\n? 1+1\nquit\n")
    check("2 =" in out, out[-500:])


def t_spam():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "spam", "--cmd", "g",
                             "--timeout", "120"], timeout=180)
    check("Traceback" not in err, err[-300:])


def t_app_args():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "args", "--cmd", "g",
                             "--", "-x", "a b"], timeout=120)
    check("argv[2]=-x" in out, out[-400:])
    check("argv[3]=a b" in out, out[-400:])


def t_gui_run():
    if not LABEL.exists():
        raise Skip("没有 LabelDesigner.exe")
    rc, out, err = run_cdbg(["run", str(LABEL), "--bp",
                             "`%s:39`" % LABEL_SRC,
                             "--cmd", "g", "--timeout", "90"], timeout=180)
    check("Breakpoint 0 hit" in out, out[-400:])


def t_gui_attach_hang():
    if not LABEL.exists():
        raise Skip("没有 LabelDesigner.exe")
    proc = subprocess.Popen([str(LABEL)], cwd=str(DESIGNER_BIN))
    try:
        time.sleep(4)
        rc, out, err = run_cdbg(["attach", str(proc.pid)], timeout=90)
        check("Id:" in out, out[-400:])
        check(proc.poll() is None, "attach 后目标被杀了")
        rc, out, err = run_cdbg(["hang", str(proc.pid), "--json"], timeout=90)
        doc = json.loads(out)
        check(len(doc["threads"]) >= 3, "线程数 %d" % len(doc["threads"]))
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_dll_line_bp():
    if not DOC_OPEN.exists() or not FRAMEWORK_SRC.exists():
        raise Skip("没有 DocumentOpenTest/Framework 源码")
    bp = "`%s:100`" % FRAMEWORK_SRC
    rc, out, err = run_cdbg(["run", str(DOC_OPEN), "--reload", "Framework.dll",
                             "--bp", bp, "--cmd", "g", "--timeout", "90"], timeout=180)
    check("Breakpoint 0 hit" in out and "DocumentManager.cpp" in out, out[-500:])


def t_no_pdb():
    exe = need_probe()
    target = BUILD / "nopdb"
    target.mkdir(exist_ok=True)
    shutil.copy2(exe, target / "probe.exe")
    rc, out, err = run_cdbg(["symbols", str(target / "probe.exe")], timeout=120)
    check("Traceback" not in err, err[-300:])
    check(("no symbols" in out.lower()) or ("deferred" in out.lower()), out[-300:])


def t_unicode_path():
    exe = need_probe()
    target = BUILD / "测试 目录 x"
    target.mkdir(exist_ok=True)
    for suffix in (".exe", ".pdb"):
        src = exe.with_suffix(suffix)
        if src.exists():
            shutil.copy2(src, target / src.name)
    rc, out, err = run_cdbg(["run", str(target / "probe.exe"), "--app", "exit",
                             "--cmd", "g"], timeout=120)
    check("Traceback" not in err, err[-300:])


def t_bad_out_dir():
    exe = need_probe()
    bad = BUILD / "no" / "such" / "dir" / "x.md"
    rc, out, err = run_cdbg(["report", str(exe), "--app", "exit", "--out", str(bad)],
                            timeout=120)
    check(rc != 0, "写失败应返回非 0")
    check("Traceback" not in err, err[-300:])


def t_replay_missing():
    rc, out, err = run_cdbg(["replay", str(BUILD / "nope.dmp")], timeout=120)
    check(rc != 0, "rc=%s" % rc)
    check("Traceback" not in err or "json" in err, err[-300:])


def t_formats():
    exe = need_probe()
    rc, text, err = run_cdbg(["report", str(exe), "--app", "unicode",
                              "--bp", "probe!anchor", "--watch", "g_text",
                              "--format", "text"], timeout=120)
    check("| 表达式 |" not in text, "text 模式不该有管道表格")
    rc, md, err = run_cdbg(["report", str(exe), "--app", "unicode",
                            "--bp", "probe!anchor", "--watch", "g_text"], timeout=120)
    check("| 表达式 |" in md, "md 模式没有表格")
    rc, js, err = run_cdbg(["report", str(exe), "--app", "unicode",
                            "--bp", "probe!anchor", "--format", "json"], timeout=120)
    json.loads(js)


def t_report_no_hit():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "exit",
                             "--bp", "probe!anchor", "--format", "json"], timeout=120)
    check("Traceback" not in err, err[-400:])
    doc = json.loads(out)
    check(doc.get("frame_total", 0) == 0 or "stack" in doc, "报告结构不对")


def t_step_to_end():
    exe = need_probe()
    rc, out, err = run_cdbg(["step", str(exe), "--app", "exit",
                             "--bp", "probe!anchor", "--steps", "3"], timeout=120)
    check("Traceback" not in err, err[-400:])


def t_watch_error():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe!anchor", "--watch", "no_such_var",
                             "--watch", "g_text", "--format", "json"], timeout=120)
    doc = json.loads(out)
    watches = doc["watches"]
    check(watches[0].get("error"), "坏表达式没标错")
    check(not watches[1].get("error"), "好表达式被带崩了")


def t_help_and_unknown():
    rc, out, err = run_cdbg(["--help"], timeout=30)
    check(rc == 0 and "usage" in (out + err).lower(), "help 异常")
    rc, out, err = run_cdbg([], timeout=30)
    check(rc == 2, "无参数应返回 2，实际 %s" % rc)


def t_legacy():
    exe = need_probe()
    rc, out, err = run_cdbg([str(exe), "--", "? 1+1", "q"], timeout=90)
    check("2 =" in out, out[-300:])


def t_concurrent():
    exe = need_probe()
    p1 = subprocess.Popen(CDBG + ["run", str(exe), "--app", "exit", "--cmd", "g"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p2 = subprocess.Popen(CDBG + ["run", str(exe), "--app", "sleep", "--app", "1",
                                  "--cmd", "g"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    out1, err1 = p1.communicate(timeout=120)
    out2, err2 = p2.communicate(timeout=120)
    check(p1.returncode == 0 and p2.returncode == 0,
          "rc=%s/%s" % (p1.returncode, p2.returncode))


def t_selftest():
    exe = need_probe()
    rc, out, err = run_cdbg(["selftest", "--exe", str(exe)], timeout=300)
    passed = out.count("PASS")
    failed = out.count("FAIL")
    check(failed == 0, "有 FAIL：\n%s" % out)
    check(passed >= 13, "只过了 %d 项" % passed)


def t_cdb_raw():
    rc, out, err = run_cdbg(["cdb", "-version"], timeout=60)
    check("version" in out.lower(), out[-200:])


def t_x86():
    exe = build_probe("x86")
    rc, out, err = run_cdbg(["run", str(exe), "--app", "exit", "--cmd", "g"], timeout=120)
    check("Traceback" not in err, err[-300:])
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe32!anchor", "--format", "json"], timeout=120)
    doc = json.loads(out)
    frame = (doc.get("stack") or [{}])[0]
    check(frame.get("line"), "x86 没解析出源码行（WOW64 断点没跳过？）")
    check(doc.get("locals"), "x86 没取到局部变量")
    check("cdb-x86" in doc.get("debugger", "").replace("/", "\\"),
          "x86 目标没默认选 cdb-x86：%s" % doc.get("debugger"))


def t_doc_commands():
    """SKILL.md 里写的命令和参数，必须真的存在（防止文档漂移）。"""
    import re
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    ref = SKILL / "reference.md"
    if ref.exists():
        text += "\n" + ref.read_text(encoding="utf-8")
    known = {"run", "session", "probe", "crash", "report", "step", "attach",
             "dump", "replay", "hang", "symbols", "version", "selftest", "cdb"}
    helps = {}
    problems = []
    for line in text.splitlines():
        subs = re.findall(r"cdbg\.py\s+([a-z][a-z0-9-]*)", line)
        if not subs:
            continue
        for sub in subs:
            if sub not in known:
                problems.append("未知子命令 %s：%s" % (sub, line.strip()[:70]))
        if len(subs) != 1:
            continue          # 一行里堆了多条命令时，参数归属无法判断，只查名字
        sub = subs[0]
        if sub in known:
            if sub not in helps:
                _, out, err = run_cdbg([sub, "--help"], timeout=30)
                helps[sub] = out + err
            for flag in re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", line):
                name = "--app" if flag.startswith("--app=") else flag
                if name not in helps[sub]:
                    problems.append("%s 不认识 %s：%s" % (sub, name,
                                                          line.strip()[:70]))
    check(not problems, "\n".join(problems[:6]))


def _job(obj):
    BUILD.mkdir(exist_ok=True)
    path = BUILD / "job.json"
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def t_probe_sym_string():
    exe = need_probe()
    job = _job({"exe": str(exe), "sym": str(exe.parent), "args": ["write-g"],
                "stops": [{"bp": "probe!anchor", "exprs": ["1+1"]}]})
    rc, out, err = run_cdbg(["probe", str(job)], timeout=120)
    check("Traceback" not in err, err[-300:])
    doc = json.loads(out)
    check(doc["stops"][0]["error"] is None, str(doc["stops"][0]["error"]))
    check(doc["stops"][0]["hits"], "没采到值")


def t_probe_no_hit():
    exe = need_probe()
    job = _job({"exe": str(exe), "args": ["exit"],
                "stops": [{"bp": "probe!anchor", "exprs": ["1"]}]})
    rc, out, err = run_cdbg(["probe", str(job)], timeout=120)
    check("Traceback" not in err, err[-300:])
    doc = json.loads(out)
    check(doc["stops"][0].get("note"), "目标退出时没给 note")


def t_report_frame():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "deep", "--app", "300",
                             "--bp", "probe!anchor", "--frame", "5",
                             "--format", "json"], timeout=180)
    doc = json.loads(out)
    locals_ = {l["name"]: l["value"] for l in doc.get("locals") or []}
    check(locals_.get("n", "").endswith("4"), "第 5 帧的 n 不是 4：%s" % locals_.get("n"))


def t_report_thread():
    if not DOC_OPEN.exists():
        raise Skip("没有 DocumentOpenTest.exe")
    rc, out, err = run_cdbg(["report", str(DOC_OPEN), "--bp",
                             "`%s:183`" % DOC_OPEN_SRC,
                             "--thread", "3", "--format", "json"], timeout=180)
    doc = json.loads(out)
    stack = doc.get("stack") or []
    check(stack, "选线程后栈为空")
    check("testOpenFileShowsEntitiesInView" not in stack[0]["text"],
          "还是主线程的栈：%s" % stack[0]["text"])


def t_ba_run():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "write-g",
                             "--ba", "w4 probe!g_sink", "--cmd", "kn 3"],
                            timeout=120)
    check("probe!bump" in out, out[-400:])


def t_ba_report():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "write-g",
                             "--ba", "w4 probe!g_sink", "--format", "json"],
                            timeout=120)
    doc = json.loads(out)
    check(doc.get("stack") and "bump" in doc["stack"][0]["text"],
          "数据断点没停在写点")


def t_interrupt_timeout():
    exe = need_probe()
    start = time.time()
    rc, out, err = run_cdbg(["session", str(exe), "--app", "loop",
                             "--interrupt-on-timeout", "--timeout", "3"],
                            timeout=60, stdin_text="g\nkn 2\nq\n")
    elapsed = time.time() - start
    check("Traceback" not in err, err[-300:])
    check(elapsed < 20, "没被打断，耗时 %.1fs" % elapsed)
    check("已中断" in out or "中断" in err, out[-300:])


def t_stdin_session():
    exe = need_probe()
    rc, out, err = run_cdbg(["session", str(exe), "--app", "stdin",
                             "--timeout", "5"],
                            timeout=40, stdin_text="g\nq\n")
    check("Traceback" not in err, err[-300:])
    check("超时" in err, "没有给出 stdin 冲突提示：%s" % err[-200:])


def t_attach_name():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        rc, out, err = run_cdbg(["attach", "--name", "probe.exe"], timeout=90)
        check("Id:" in out, out[-300:])
        check(proc.poll() is None, "attach 把目标杀了")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_crash_json():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-av", "--json"],
                            timeout=120)
    doc = json.loads(out)
    check(doc["exception"]["code"].lower() == "c0000005",
          doc["exception"].get("code"))


def t_hang_json_cpu():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "deadlock"], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.2)
        rc, out, err = run_cdbg(["hang", str(proc.pid), "--json"], timeout=90)
        doc = json.loads(out)
        check(doc.get("cpu"), "没有 CPU 时间")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_watch_injection():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe!anchor", "--watch", "g_text; q",
                             "--format", "json"], timeout=120)
    check("Traceback" not in err, err[-300:])
    json.loads(out)


def t_app_negative():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "args", "--app=-x",
                             "--cmd", "g"], timeout=120)
    check("argv[2]=-x" in out, out[-300:])


def t_crash_dump_replay():
    exe = need_probe()
    dmp = BUILD / "av.dmp"
    if dmp.exists():
        dmp.unlink()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-av",
                             "--dump", str(dmp)], timeout=180)
    check(dmp.exists(), "dump 没生成")
    rc, out, err = run_cdbg(["replay", str(dmp), "--cmd", ".exr -1"], timeout=120)
    check("c0000005" in out.lower(), out[-400:])


def t_step_mode_out():
    exe = need_probe()
    rc, out, err = run_cdbg(["step", str(exe), "--app", "write-g",
                             "--bp", "probe!bump", "--mode", "out",
                             "--steps", "2"], timeout=120)
    check("Traceback" not in err, err[-300:])


def t_echo_strip_unit():
    sys.path.insert(0, str(SKILL / "scripts"))
    from cdbkit.core import clean_output
    check(clean_output("g_sink = 0n5\n0:000> ", "g") == "g_sink = 0n5",
          "值里含 g 的首行被删了")
    check(clean_output("0:000> g\nBreakpoint 0 hit\n", "g") == "Breakpoint 0 hit",
          "提示符回显没被去掉")


def t_utf8_chunk():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "spam-unicode",
                             "--cmd", "g", "--timeout", "60"], timeout=120)
    check("\ufffd" not in out, "输出里有替换字符（分块解码把中文切坏了）")
    check("中文" in out, "中文输出丢了")


def t_deferred_warning():
    if not DOC_OPEN.exists():
        raise Skip("没有 DocumentOpenTest.exe")
    rc, out, err = run_cdbg(["run", str(DOC_OPEN), "--bp",
                             "`%s:100`" % FRAMEWORK_SRC,
                             "--cmd", "g", "--timeout", "60"], timeout=120)
    check("deferred 的" in err, "没提示 deferred 断点")


def t_cond_breakpoint():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "write-g",
                             "--bp", "probe!bump", "--on-hit",
                             ".if (poi(g_sink)>=6) {} .else {gc}",
                             "--cmd", "g", "--cmd", "?? g_sink"], timeout=120)
    check("0n6" in out, out[-400:])


def t_on_hit_pairing():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "exit",
                             "--bp", "probe!main", "--on-hit", "? 1",
                             "--on-hit", "? 2"], timeout=60)
    check(rc != 0, "多出来的 --on-hit 应该报错")
    check("--on-hit" in (out + err), out[-200:] + err[-200:])


def _write_script(lines):
    BUILD.mkdir(exist_ok=True)
    path = BUILD / "t.cdb"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def t_script_mode():
    exe = need_probe()
    script = _write_script([".reload /f probe.exe", "bp probe!anchor", "g",
                            "? 1+1", "q"])
    rc, out, err = run_cdbg(["run", str(exe), "--app", "unicode",
                             "--script", str(script)], timeout=120)
    check("2 =" in out, out[-300:])


def t_script_conflict():
    exe = need_probe()
    script = _write_script(["q"])
    rc, out, err = run_cdbg(["run", str(exe), "--script", str(script),
                             "--cmd", "? 1+1"], timeout=60)
    check(rc == 2, "rc=%s" % rc)
    check("不能同时用" in err, err[-200:])


def t_noninvasive_attach():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        rc, out, err = run_cdbg(["attach", str(proc.pid), "--noninvasive"],
                                timeout=90)
        check("Id:" in out, out[-300:])
        check(proc.poll() is None, "noninvasive 附加把目标杀了")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_dump_mini():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        dmp = BUILD / "mini.dmp"
        if dmp.exists():
            dmp.unlink()
        rc, out, err = run_cdbg(["dump", "--pid", str(proc.pid), "--kind", "mini",
                                 "--out", str(dmp)], timeout=90)
        check(dmp.exists(), "mini dump 没生成")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_report_from_dump():
    exe = need_probe()
    dmp = BUILD / "full.dmp"
    if dmp.exists():
        dmp.unlink()
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        rc, out, err = run_cdbg(["dump", "--pid", str(proc.pid), "--out", str(dmp)],
                                timeout=120)
        check(dmp.exists(), "dump 没生成")
    finally:
        proc.kill()
        proc.wait(timeout=10)
    rc, out, err = run_cdbg(["report", "--dump", str(dmp), "--format", "json"],
                            timeout=120)
    doc = json.loads(out)
    check(doc.get("frame_total", 0) > 0, "dump 报告没有栈")


def t_report_max_limits():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "deep", "--app", "100",
                             "--bp", "probe!anchor", "--max-frames", "3",
                             "--max-threads", "2", "--max-modules", "3",
                             "--max-value-chars", "10", "--format", "json"],
                            timeout=120)
    doc = json.loads(out)
    check(len(doc["stack"]) == 3, "帧数没被限制：%d" % len(doc["stack"]))
    check(len(doc["modules"]) <= 3, "模块数没被限制")
    check(len(doc["threads"]) <= 2, "线程数没被限制")


def t_full_report():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe!anchor", "--full", "--format", "json"],
                            timeout=120)
    doc = json.loads(out)
    check(doc.get("registers"), "--full 没带寄存器")


def t_first_chance_cpp():
    exe = need_probe()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-throw",
                             "--sxe", "eh"], timeout=120)
    check("e06d7363" in out.lower(), out[-400:])
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-av",
                             "--first-chance"], timeout=120)
    check("c0000005" in out.lower(), out[-400:])


def t_symbols_symchk():
    exe = need_probe()
    rc, out, err = run_cdbg(["symbols", str(exe), "--symchk"], timeout=120)
    check("Traceback" not in err, err[-300:])
    check("符号状态" in err, err[-300:])


def t_sxe_modload():
    if not DOC_OPEN.exists():
        raise Skip("没有 DocumentOpenTest.exe")
    rc, out, err = run_cdbg(["run", str(DOC_OPEN), "--sxe", "ld:Framework.dll",
                             "--cmd", "g", "--timeout", "60"], timeout=120)
    check("ModLoad" in out and "Framework.dll" in out, out[-400:])


def t_log_and_record():
    exe = need_probe()
    log = BUILD / "run.log"
    if log.exists():
        log.unlink()
    run_cdbg(["run", str(exe), "--app", "exit", "--cmd", "g", "--log", str(log)],
             timeout=60)
    check(log.exists() and log.stat().st_size > 0, "--log 没落盘")

    rec = BUILD / "session.txt"
    if rec.exists():
        rec.unlink()
    run_cdbg(["session", str(exe), "--app", "sleep", "--app", "5",
              "--record", str(rec)], timeout=60, stdin_text="? 1+1\nq\n")
    check(rec.exists() and rec.stat().st_size > 0, "--record 没落盘")


def t_replay_json():
    exe = need_probe()
    dmp = BUILD / "av.dmp"
    if dmp.exists():
        dmp.unlink()
    run_cdbg(["crash", str(exe), "--app", "crash-av", "--dump", str(dmp)],
             timeout=120)
    rc, out, err = run_cdbg(["replay", str(dmp), "--json"], timeout=120)
    doc = json.loads(out)
    check(doc["exception"]["code"].lower() == "c0000005",
          doc["exception"].get("code"))


def t_hang_state():
    exe = need_probe()
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        rc, out, err = run_cdbg(["hang", str(proc.pid), "--json"], timeout=90)
        doc = json.loads(out)
        check(doc["threads"], "没线程")
        check(doc["threads"][0].get("suspend") is not None, "没解析 suspend")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_flag_smoke():
    exe = need_probe()
    base = ["run", str(exe), "--app", "exit", "--cmd", "g", "--timeout", "30"]
    variants = [
        ["--debug-heap"], ["--no-lines"], ["--verbose"], ["--sym-verbose"],
        ["--sym", str(exe.parent)], ["--image-path", str(exe.parent)],
        ["--source-path", str(HERE)], ["--eval", "C++"], ["--child"],
        ["--no-reload"],
    ]
    for extra in variants:
        rc, out, err = run_cdbg(base + extra, timeout=90)
        check("Traceback" not in err, "%s -> %s" % (extra, err[-200:]))


def t_flag_coverage():
    import re
    cli = (SKILL / "scripts/cdbkit/cli.py").read_text(encoding="utf-8")
    tests = Path(__file__).read_text(encoding="utf-8")
    decorative = {"--cdb", "--sym-server", "--break-on-start", "--no-quit"}
    flags = sorted(set(re.findall(r'add_argument\("(--[a-z][a-z-]*)"', cli)))
    missing = [f for f in flags if f not in tests and f not in decorative]
    check(not missing, "这些参数没有测试：%s" % ", ".join(missing))


def t_orphan_cleanup():
    exe = need_probe()

    def count(name):
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq " + name, "/NH"],
                             capture_output=True, text=True, errors="replace",
                             timeout=30).stdout
        return out.lower().count(name.lower())

    before = count("cdb.exe") + count("probe.exe")
    proc = subprocess.Popen([sys.executable, str(SKILL / "scripts/cdbg.py"),
                             "run", str(exe), "--app", "sleep",
                             "--app", "30", "--cmd", "g"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    time.sleep(2.0)
    proc.kill()
    proc.wait(timeout=10)
    time.sleep(2.5)
    after = count("cdb.exe") + count("probe.exe")
    check(after <= before, "留下 %d 个孤儿进程" % (after - before))


def t_parser_fuzz():
    sys.path.insert(0, str(SKILL / "scripts"))
    import random
    import string
    from cdbkit import report
    pool = ["", chr(0), "00 ", "0:000>", "x" * 500, "中文 \n ",
            "00 00000000`00000000 00000000`00000000"]
    for _ in range(300):
        pool.append("".join(random.choice(string.printable)
                            for _ in range(random.randint(0, 120))))
    errors = 0
    for text in pool:
        for fn in (report.parse_frames, report.parse_locals, report.parse_threads,
                   report.parse_modules, report.parse_exception):
            try:
                fn(text)
            except Exception:
                errors += 1
    check(errors == 0, "%d 次解析抛异常" % errors)


def t_perf_guard():
    exe = need_probe()
    start = time.time()
    run_cdbg(["run", str(exe), "--app", "exit", "--cmd", "g"], timeout=60)
    run_cost = time.time() - start
    start = time.time()
    run_cdbg(["report", str(exe), "--app", "unicode", "--bp", "probe!anchor",
              "--format", "text"], timeout=60)
    report_cost = time.time() - start
    check(run_cost < 5, "run 太慢：%.2fs" % run_cost)
    check(report_cost < 8, "report 太慢：%.2fs" % report_cost)


def t_probe_expr_sugar():
    exe = need_probe()
    job = _job({"exe": str(exe), "args": ["write-g"],
                "stops": [{"bp": "probe!anchor", "exprs": ["g_sink", "? @$tid"],
                           "cmds": ["?? g_sink + 1"]}]})
    rc, out, err = run_cdbg(["probe", str(job)], timeout=120)
    doc = json.loads(out)
    values = doc["stops"][0]["hits"][0]["values"]
    check("0n15" in values.get("g_sink", ""), values.get("g_sink"))
    check("Evaluate expression" in values.get("? @$tid", ""), values.get("? @$tid"))
    check(any("0n16" in str(v) for k, v in values.items() if k.startswith("??")),
          "cmds 没执行：%s" % list(values))


def t_source_context():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "unicode",
                             "--bp", "probe!anchor", "--source", "2",
                             "--format", "json"], timeout=120)
    doc = json.loads(out)
    src = doc.get("source") or {}
    texts = " ".join(text for _, text in src.get("lines") or [])
    check("anchor" in texts, "源码内容不对")


def t_bp_pass():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "write-g",
                             "--bp", "probe!bump", "--bp-pass", "3",
                             "--cmd", "g", "--cmd", "?? g_sink"], timeout=120)
    check("0n3" in out, out[-300:])


def t_extra_cmd():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "write-g",
                             "--bp", "probe!anchor",
                             "--cmd", "dd /c 2 &g_sink", "--format", "json"],
                            timeout=120)
    doc = json.loads(out)
    extra = doc.get("extra") or []
    check(extra, "附加命令没执行")
    check(re.search(r"[0-9a-f]{8}", extra[0]["out"] or ""), extra[0]["out"][:200])


def t_symserver_env():
    sys.path.insert(0, str(SKILL / "scripts"))
    from cdbkit import core
    opts = core.Options(sym_server="https://example.invalid/symbols")
    path = opts.env().get("_NT_SYMBOL_PATH", "")
    check("srv*" in path and "example.invalid" in path, path)
    check(core.child_env(sym="C:\\sym")["_NT_SYMBOL_PATH"] == "C:\\sym",
          "字符串 sym 又被按字符拆了")


def t_long_path_graceful():
    exe = need_probe()
    root = Path(BUILD / ("lp_" + "x" * 90))
    deep = root / ("y" * 90) / ("z" * 40)
    try:
        deep.mkdir(parents=True, exist_ok=True)
        for suffix in (".exe", ".pdb"):
            shutil.copy(str(exe.with_suffix(suffix)), str(deep / ("probe" + suffix)))
    except OSError as exc:
        raise Skip("长路径建不出来：%s" % exc)
    target = deep / "probe.exe"
    if len(str(target)) < 270:
        raise Skip("路径不够长（%d）" % len(str(target)))
    rc, out, err = run_cdbg(["run", str(target), "--app", "exit", "--cmd", "g",
                             "--timeout", "30"], timeout=90)
    check("Traceback" not in err, err[-300:])
    check("路径过长" in err, err[-300:])


def t_special_path():
    exe = need_probe()
    odd = BUILD / "a&b%c^d (x)"
    try:
        odd.mkdir(parents=True, exist_ok=True)
        for suffix in (".exe", ".pdb"):
            shutil.copy(str(exe.with_suffix(suffix)), str(odd / ("probe" + suffix)))
    except OSError as exc:
        raise Skip("特殊字符目录建不出来：%s" % exc)
    rc, out, err = run_cdbg(["run", str(odd / "probe.exe"), "--app", "exit",
                             "--cmd", "g", "--timeout", "30"], timeout=90)
    check("Traceback" not in err, err[-300:])
    check("0:000>" in out, out[-300:])


def t_break_on_start():
    exe = need_probe()
    rc, out, err = run_cdbg(["run", str(exe), "--app", "exit",
                             "--break-on-start", "--cmd", "g",
                             "--timeout", "30"], timeout=90)
    check("Traceback" not in err, err[-300:])
    check(rc == 0, "rc=%s" % rc)


def _vs_toolsets():
    """返回 (vcvars64.bat, [工具集版本前缀])，找不到 VS 就返回 (None, [])。"""
    roots = [Path(r"C:\Program Files\Microsoft Visual Studio"),
             Path(r"C:\Program Files (x86)\Microsoft Visual Studio")]
    for root in roots:
        if not root.exists():
            continue
        for vcvars in root.glob("*/*/VC/Auxiliary/Build/vcvars64.bat"):
            tools = vcvars.parents[3] / "VC" / "Tools" / "MSVC"
            if not tools.is_dir():
                continue
            vers = []
            for d in tools.iterdir():
                parts = d.name.split(".")
                if len(parts) >= 2:
                    vers.append(".".join(parts[:2]))
            if vers:
                return vcvars, sorted(set(vers))
    return None, []


def t_toolset_matrix():
    """同一份源码用各代 MSVC 工具集编译，cdb 都要能读到符号/行号。"""
    vcvars, vers = _vs_toolsets()
    if not vcvars:
        raise Skip("没装 Visual Studio")
    tested = []
    for ver in vers:
        out = BUILD / ("ts_" + ver.replace(".", ""))
        out.mkdir(parents=True, exist_ok=True)
        bat = BUILD / ("build_ts.bat")
        bat.write_text(
            '@echo off\r\ncall "%s" -vcvars_ver=%s >nul\r\n'
            'cl /nologo /Zi /EHsc /std:c++17 /W3 /Fe:"%s\\probe.exe" '
            '/Fd:"%s\\probe.pdb" "%s"\r\n'
            % (vcvars, ver, out, out, SKILL / "tests" / "probe.cpp"),
            encoding="ascii")
        subprocess.run(["cmd", "/c", str(bat)], capture_output=True, timeout=300)
        exe = out / "probe.exe"
        if not exe.exists():
            continue
        rc, text, err = run_cdbg(["report", str(exe), "--app", "unicode",
                                  "--bp", "probe!anchor", "--format", "json"],
                                 timeout=120)
        try:
            doc = json.loads(text)
        except Exception:
            raise AssertionError("%s 的报告不是 JSON：%s" % (ver, text[:200]))
        frame = (doc.get("stack") or [{}])[0]
        check(frame.get("line"), "%s 编译的 PDB 没解析出行号" % ver)
        tested.append(ver)
    check(tested, "一个工具集都没测到")


def t_cdb_flag():
    cdb = SKILL / "cdb-x64" / "cdb.exe"
    if not cdb.exists():
        raise Skip("没有自带 cdb")
    rc, out, err = run_cdbg(["--cdb", str(cdb), "version"], timeout=60)
    check(rc == 0 and str(cdb) in out, "rc=%s out=%s err=%s" % (rc, out[-200:], err[-200:]))
    rc, out, err = run_cdbg(["version", "--cdb", str(cdb)], timeout=60)
    check(rc == 0 and str(cdb) in out, "子命令后置 --cdb 也坏了")


def t_x86_data_bp():
    exe = build_probe("x86")
    rc, out, err = run_cdbg(["run", str(exe), "--app", "write-g",
                             "--ba", "w4 probe32!g_sink",
                             "--cmd", "kn 2"], timeout=120)
    check("probe32!bump" in out, "数据断点没停在写点：%s" % out[-300:])
    check("自动改用" not in err,
          "x86 目标本来就该用 cdb-x86，不该再有切换提示：%s" % err[-200:])


def mdmp_arch(path):
    """读 minidump 的 SystemInfo.ProcessorArchitecture；0=x86，9=x64。"""
    data = Path(path).read_bytes()
    count = int.from_bytes(data[8:12], "little")
    rva = int.from_bytes(data[12:16], "little")
    for i in range(min(count, 64)):
        kind = int.from_bytes(data[rva + 12 * i:rva + 12 * i + 4], "little")
        off = int.from_bytes(data[rva + 12 * i + 8:rva + 12 * i + 12], "little")
        if kind == 7:
            return int.from_bytes(data[off:off + 2], "little")
    return None


def _make_dump(exe, path, cdb=None):
    path.unlink(missing_ok=True)
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        args = ["dump", "--pid", str(proc.pid), "--out", str(path)]
        if cdb:
            args = ["--cdb", str(cdb)] + args
        rc, out, err = run_cdbg(args, timeout=90)
        check(path.exists(), "dump 没生成：%s" % err[-300:])
    finally:
        proc.kill()
        proc.wait(timeout=10)
    return path


def t_arch_mismatch():
    need_probe()
    x86cdb = SKILL / "cdb-x86" / "cdb.exe"
    if not x86cdb.exists():
        raise Skip("没有 cdb-x86")
    rc, out, err = run_cdbg(["--cdb", str(x86cdb), "run", str(PROBE),
                             "--app", "exit", "--cmd", "g"], timeout=60)
    check(rc == 2, "rc=%s" % rc)
    check("32 位调试器不能调 64 位目标" in err, err[-300:])
    check("Traceback" not in err, err[-300:])


def t_dump_arch():
    exe = build_probe("x86")
    native = _make_dump(exe, BUILD / "x86_native.dmp")
    check(mdmp_arch(native) == 0, "原生 x86 cdb 的 dump 架构是 %s" % mdmp_arch(native))
    forced = _make_dump(exe, BUILD / "x86_forced.dmp", cdb=SKILL / "cdb-x64" / "cdb.exe")
    check(mdmp_arch(forced) == 9,
          "x64 cdb 抓的 32 位 dump 应该标成 9，实际 %s" % mdmp_arch(forced))


def t_dump_auto_debugger():
    exe = build_probe("x86")
    dmp = _make_dump(exe, BUILD / "x86_auto.dmp")
    start = time.time()
    rc, out, err = run_cdbg(["report", "--dump", str(dmp), "--format", "json"],
                            timeout=120)
    elapsed = time.time() - start
    doc = json.loads(out)
    check("cdb-x86" in doc.get("debugger", "").replace("/", "\\"),
          "x86 dump 没选 cdb-x86：%s" % doc.get("debugger"))
    check((doc.get("frame_total") or 0) >= 1, "dump 里没解析出栈")
    check(elapsed < 10, "report --dump 用了 %.1fs（符号路径又去联网了？）" % elapsed)


def t_report_debugger():
    exe = need_probe()
    rc, out, err = run_cdbg(["report", str(exe), "--app", "exit",
                             "--format", "json"], timeout=90)
    doc = json.loads(out)
    check("cdb-x64" in doc.get("debugger", "").replace("/", "\\"),
          "64 位目标没选 cdb-x64：%s" % doc.get("debugger"))


def _write_fake_pe(path, machine):
    data = bytearray(0x88)
    data[0:2] = b"MZ"
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80:0x84] = b"PE\0\0"
    data[0x84:0x86] = int(machine).to_bytes(2, "little")
    Path(path).write_bytes(data)


def t_arm64_rejected():
    BUILD.mkdir(exist_ok=True)
    fake = BUILD / "arm64_fake.exe"
    _write_fake_pe(fake, 0xAA64)
    rc, out, err = run_cdbg(["run", str(fake), "--cmd", "g"], timeout=30)
    check(rc == 2, "rc=%s" % rc)
    check("ARM64" in err, err[-300:])
    check("Traceback" not in err, err[-300:])


def t_session_line_bp():
    exe = need_probe()
    src = HERE / "probe.cpp"
    rc, out, err = run_cdbg(
        ["session", str(exe), "--app", "unicode", "--timeout", "30"],
        timeout=60,
        stdin_text="bp `%s:27`\ng\nkn 1\nq\n" % src)
    check("Traceback" not in err, err[-300:])
    check("Breakpoint" in out and "probe.cpp" in out,
          "session 源码行断点没命中：%s" % out[-400:])


def t_probe_line_bp():
    exe = need_probe()
    src = HERE / "probe.cpp"
    job = _job({"exe": str(exe), "args": ["unicode"],
                "stops": [{"bp": "`%s:27`" % src, "exprs": ["id_unit"]}]})
    rc, out, err = run_cdbg(["probe", str(job)], timeout=120)
    check("Traceback" not in err, err[-300:])
    doc = json.loads(out)
    check(doc["stops"][0]["hits"], "probe 源码行断点没命中：%s" % doc["stops"][0])


def t_attach_name_x86():
    exe = build_probe("x86")
    proc = subprocess.Popen([str(exe), "sleep", "30"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.8)
        rc, out, err = run_cdbg(["attach", "--name", "probe32.exe"], timeout=90)
        check("Id:" in out, out[-300:])
        check("cdb-x86" in err.replace("/", "\\"),
              "按名附加 32 位进程没选 cdb-x86：%s" % err[-200:])
        check(proc.poll() is None, "attach 把目标杀了")
    finally:
        proc.kill()
        proc.wait(timeout=10)


def t_probe_explicit_cdb():
    exe = need_probe()
    x86cdb = SKILL / "cdb-x86" / "cdb.exe"
    if not x86cdb.exists():
        raise Skip("没有 cdb-x86")
    job = _job({"exe": str(exe), "args": ["exit"],
                "stops": [{"bp": "probe!main", "exprs": ["1"]}]})
    rc, out, err = run_cdbg(["--cdb", str(x86cdb), "probe", str(job)], timeout=60)
    check(rc == 2, "rc=%s out=%s err=%s" % (rc, out[-200:], err[-200:]))
    check("32 位调试器不能调 64 位目标" in err, err[-300:])


def t_probe_hits():
    exe = need_probe()
    job = _job({"exe": str(exe), "args": ["write-g"],
                "stops": [{"bp": "probe!bump", "exprs": ["g_sink"],
                           "hits": 3, "continue": False}]})
    rc, out, err = run_cdbg(["probe", str(job)], timeout=120)
    check("Traceback" not in err, err[-300:])
    doc = json.loads(out)
    hits = doc["stops"][0]["hits"]
    check(len(hits) == 3, "hits=3 只采到 %d 次" % len(hits))


def t_probe_cli_timeout():
    exe = need_probe()
    job = _job({"exe": str(exe), "args": ["unicode"],
                "stops": [{"bp": "probe!anchor", "exprs": ["1"]}]})
    rc, out, err = run_cdbg(["probe", str(job), "--timeout", "90"], timeout=120)
    check("Traceback" not in err, err[-300:])
    doc = json.loads(out)
    check(doc["stops"][0]["hits"], "probe --timeout 没采到值：%s" % doc["stops"][0])


def _debug_session():
    sys.path.insert(0, str(SKILL / "scripts"))
    from cdbkit.debug import DebugSession
    return DebugSession()


def t_parse_dx_unit():
    sys.path.insert(0, str(SKILL / "scripts"))
    from cdbkit.inspect import parse_dx, parse_number
    tree = parse_dx(
        'g_big            : { size=0x5 } [Type: std::vector<int,std::allocator<int> >]\n'
        '    [0]              : 0 [Type: int]\n'
        '    [1]              : 1 [Type: int]\n')
    check(tree and tree["type"].startswith("std::vector"), tree)
    check(len(tree["children"]) == 2, tree)
    check(parse_number("0x5") == 5 and parse_number("0n6") == 6, "数字解析失败")


def t_session_api_structs():
    exe = need_probe()
    sess = _debug_session()
    try:
        st = sess.launch(str(exe), args=["structs"], timeout=30)
        check(st.get("ok") and st.get("alive"), st)
        bp = sess.set_breakpoint("probe!anchor")
        check(bp.get("ok") and not bp.get("deferred"), bp)
        go = sess.cont(timeout=30)
        check(go.get("stopped") and "anchor" in (go.get("location") or {}).get("symbol", ""), go)
        customers = sess.inspect("g_customers", depth=3, max_items=8)
        check(customers.get("ok"), customers)
        node = customers["node"]
        check(node.get("kind") == "container" and node.get("size") == 2, node)
        item0 = node["children"][0]
        names = {c["name"]: c for c in item0.get("children") or []}
        check(names.get("name", {}).get("value") == "alpha", item0)
        scores = names.get("scores", {})
        check([c.get("value") for c in scores.get("children") or []] == ["90", "85", "77"],
              scores)
        graph = sess.inspect("g_graph", depth=3, max_items=8)["node"]
        check(graph.get("kind") == "container" and graph.get("size") == 2, graph)
        first = graph["children"][0]["children"]
        keys = {c["name"]: c.get("value") for c in first}
        check(keys.get("first") == "left", graph["children"][0])
        page = sess.inspect("g_customers", depth=2, max_items=1, offset=1)["node"]
        check(page.get("offset") == 1 and page["children"][0]["name"] == "[1]", page)
        check(page.get("truncated"), page)
    finally:
        sess.close()


def t_inspect_cycle_tree():
    exe = need_probe()
    sess = _debug_session()
    try:
        sess.launch(str(exe), args=["structs"], timeout=30)
        sess.set_breakpoint("probe!anchor")
        sess.cont(timeout=30)
        linked = sess.inspect("g_list", depth=5, max_items=8)["node"]
        check(linked.get("kind") == "pointer", linked)
        # 走到环：第三跳 next 应标 cycle
        hop = linked
        seen_cycle = False
        for _ in range(5):
            kids = {c["name"]: c for c in hop.get("children") or []}
            nxt = kids.get("next")
            if not nxt:
                break
            if nxt.get("kind") == "cycle" or nxt.get("cycle"):
                seen_cycle = True
                break
            hop = nxt
        check(seen_cycle, linked)
        tree = sess.inspect("g_tree", depth=3, max_items=8)["node"]
        kids = {c["name"]: c for c in tree.get("children") or []}
        check(kids.get("value", {}).get("value") == "1", tree)
        left = {c["name"]: c for c in (kids.get("left") or {}).get("children") or []}
        check(left.get("value", {}).get("value") == "2", tree)
    finally:
        sess.close()


def t_session_condition_bp():
    exe = need_probe()
    sess = _debug_session()
    try:
        sess.launch(str(exe), args=["write-g"], timeout=30)
        bp = sess.set_breakpoint("probe!bump", condition="g_sink >= 6")
        check(bp.get("ok"), bp)
        go = sess.cont(timeout=30)
        check(go.get("stopped"), go)
        sink = sess.eval("g_sink")
        check(sink.get("ok") and "6" in str(sink.get("value")), sink)
    finally:
        sess.close()


def _mcp_rpc(proc, method, params=None, msg_id=1):
    msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    check(line, "MCP 没有返回")
    return json.loads(line)


def _mcp_call(proc, name, args=None, msg_id=1):
    reply = _mcp_rpc(proc, "tools/call",
                     {"name": name, "arguments": args or {}}, msg_id)
    result = reply.get("result") or {}
    text = ((result.get("content") or [{}])[0]).get("text") or "{}"
    return json.loads(text), bool(result.get("isError"))


def t_mcp_session():
    exe = need_probe()
    proc = subprocess.Popen(
        [sys.executable, str(SKILL / "scripts" / "cdb_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    try:
        init = _mcp_rpc(proc, "initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }, 1)
        check(init.get("result", {}).get("serverInfo", {}).get("name") == "msvc-cdb-debug",
              init)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        tools = _mcp_rpc(proc, "tools/list", {}, 2)["result"]["tools"]
        names = {t["name"] for t in tools}
        for need in ("debug_launch", "debug_break", "debug_continue",
                     "debug_wait", "debug_snapshot",
                     "debug_inspect", "debug_close"):
            check(need in names, "缺少工具 %s" % need)
        launched, err = _mcp_call(proc, "debug_launch",
                                  {"exe": str(exe), "args": ["structs"],
                                   "timeout": 30}, 3)
        check(launched.get("ok") and not err, launched)
        bp, err = _mcp_call(proc, "debug_break", {"location": "probe!anchor"}, 4)
        check(bp.get("ok") and not err, bp)
        go, err = _mcp_call(proc, "debug_continue", {"timeout": 30}, 5)
        check(go.get("stopped") and not err, go)
        stack, err = _mcp_call(proc, "debug_stack", {"max_frames": 4}, 6)
        check(stack.get("ok") and stack.get("frames"), stack)
        ins, err = _mcp_call(proc, "debug_inspect",
                             {"expr": "g_customers", "depth": 3, "max_items": 4}, 7)
        check(ins.get("ok") and not err, ins)
        item = ins["node"]["children"][0]
        fields = {c["name"]: c.get("value") for c in item.get("children") or []}
        check(fields.get("name") == "alpha", item)
        closed, err = _mcp_call(proc, "debug_close", {}, 8)
        check(closed.get("ok") and not err, closed)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)


def t_mcp_stdio_handshake():
    """stdio 主路径必须是换行 JSON-RPC，stdout 不能夹日志。"""
    proc = subprocess.Popen(
        [sys.executable, str(SKILL / "scripts" / "cdb_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    try:
        init = _mcp_rpc(proc, "initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }, 1)
        check("result" in init, init)
        check(init["result"].get("protocolVersion") == "2025-03-26", init)
        check(init["result"].get("serverInfo", {}).get("name") == "msvc-cdb-debug",
              init)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        listed = _mcp_rpc(proc, "tools/list", {}, 2)
        names = {t["name"] for t in listed["result"]["tools"]}
        check("debug_eval" in names and "debug_inspect" in names, names)
        ping = _mcp_rpc(proc, "ping", {}, 3)
        check(ping.get("result") == {}, ping)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)


def t_mcp_probe_loop():
    """同一会话里先打印 a，再下新断点打印 b，进程不能重启。"""
    exe = need_probe()
    proc = subprocess.Popen(
        [sys.executable, str(SKILL / "scripts" / "cdb_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    try:
        _mcp_rpc(proc, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }, 1)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        launched, err = _mcp_call(proc, "debug_launch",
                                  {"exe": str(exe), "args": ["write-g"],
                                   "timeout": 30}, 2)
        check(launched.get("ok") and not err, launched)
        pid = launched.get("pid")
        check(pid, launched)
        bp, err = _mcp_call(proc, "debug_break", {"location": "probe!bump"}, 3)
        check(bp.get("ok") and not err, bp)
        go, err = _mcp_call(proc, "debug_continue", {"timeout": 30}, 4)
        check(go.get("stopped") and not err, go)
        first, err = _mcp_call(proc, "debug_eval", {"expr": "g_sink"}, 5)
        check(first.get("ok") and not err, first)
        a = str(first.get("value") or "")
        check(a != "", first)
        go2, err = _mcp_call(proc, "debug_continue", {"timeout": 30}, 6)
        check(go2.get("stopped") and not err, go2)
        second, err = _mcp_call(proc, "debug_eval", {"expr": "g_sink"}, 7)
        check(second.get("ok") and not err, second)
        b = str(second.get("value") or "")
        check(b != "" and b != a, "第二次探针应看到变化后的 g_sink：%s -> %s" % (a, b))
        status, err = _mcp_call(proc, "debug_status", {}, 8)
        check(status.get("ok") and not err, status)
        check(status.get("pid") == pid, "探针回路重启了进程：%s -> %s" % (pid, status.get("pid")))
        closed, err = _mcp_call(proc, "debug_close", {}, 9)
        check(closed.get("ok") and not err, closed)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)


def t_async_continue_snapshot():
    """GUI 路径：continue 立刻返回，wait 等到断点，snapshot 一次取现场。"""
    exe = need_probe()
    sess = _debug_session()
    try:
        sess.launch(str(exe), args=["write-g"], timeout=30)
        sess.set_breakpoint("probe!bump")
        go = sess.cont(wait=False)
        check(go.get("running") and not go.get("stopped"), go)
        st = sess.status()
        check(st.get("running"), st)
        hit = sess.wait(timeout=30)
        check(hit.get("stopped") and hit.get("reason") == "breakpoint", hit)
        snap = sess.snapshot(max_frames=6)
        check(snap.get("ok") and snap.get("stack"), snap)
        vals = sess.eval(exprs=["g_sink", "1+1"])
        check(vals.get("ok") and len(vals.get("values") or []) == 2, vals)
    finally:
        sess.close()


def t_interrupt_recovers_thread():
    """continue 超时打断后，不能停在 DbgBreakPoint 注入线程上。"""
    exe = need_probe()
    sess = _debug_session()
    try:
        sess.launch(str(exe), args=["loop"], timeout=20)
        go = sess.cont(timeout=3)
        check(go.get("stopped") and not go.get("exited"), go)
        check(go.get("reason") == "interrupt", go)
        loc = ((go.get("location") or {}).get("symbol") or "").lower()
        check("dbgbreakpoint" not in loc and "dbguiremotebreakin" not in loc, go)
        st = sess.status()
        top = ((st.get("location") or {}).get("symbol") or "").lower()
        check("dbgbreakpoint" not in top and "dbguiremotebreakin" not in top, st)
        stack = sess.stack(max_frames=8)
        blob = " ".join((f.get("text") or "") + " " + (f.get("symbol") or "")
                        for f in (stack.get("frames") or [])).lower()
        check("dbgbreakpoint" not in blob and "probe" in blob, stack)
        threads = sess.threads()
        check(any(t.get("current") for t in threads.get("threads") or []), threads)
        check(not any(t.get("current") and "dbgbreakpoint" in (t.get("top") or "").lower()
                      for t in threads.get("threads") or []), threads)
    finally:
        sess.close()


def t_mcp_dump_roundtrip():
    exe = need_probe()
    dmp = BUILD / "mcp.dmp"
    if dmp.exists():
        dmp.unlink()
    sess = _debug_session()
    try:
        sess.launch(str(exe), args=["crash-av"], timeout=30)
        go = sess.cont(timeout=30)
        check(go.get("stopped") or go.get("exited") or go.get("reason") == "exception", go)
        # 崩溃后会话可能还在；直接让 CLI 抓 dump 更稳
    finally:
        sess.close()
    rc, out, err = run_cdbg(["crash", str(exe), "--app", "crash-av",
                             "--dump", str(dmp)], timeout=90)
    check(dmp.exists(), "dump 没生成：%s %s" % (out[-200:], err[-200:]))
    proc = subprocess.Popen(
        [sys.executable, str(SKILL / "scripts" / "cdb_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    try:
        _mcp_rpc(proc, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }, 1)
        opened, err = _mcp_call(proc, "debug_open_dump",
                                {"path": str(dmp), "timeout": 30}, 2)
        check(opened.get("ok") and not err, opened)
        stack, err = _mcp_call(proc, "debug_stack", {"max_frames": 8}, 3)
        check(stack.get("ok") and stack.get("frames"), stack)
        _mcp_call(proc, "debug_close", {}, 4)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


TESTS = [
    ("A", t_exit_clean), ("A", t_bad_exe), ("A", t_session_bad_exe),
    ("A", t_crash_av), ("A", t_crash_throw), ("A", t_crash_abort),
    ("A", t_crash_stack), ("A", t_crash_fpe),
    ("A", t_timeout_loop), ("A", t_deadlock_hang), ("A", t_threads_run),
    ("A", t_deep_report), ("A", t_big_report), ("A", t_unicode_watch),
    ("A", t_prompt_spoof), ("A", t_spam), ("A", t_app_args),
    ("B", t_gui_run), ("B", t_gui_attach_hang), ("C", t_dll_line_bp),
    ("C", t_no_pdb), ("C", t_unicode_path), ("C", t_bad_out_dir),
    ("C", t_replay_missing), ("C", t_x86),
    ("D", t_formats), ("D", t_report_no_hit), ("D", t_step_to_end),
    ("D", t_watch_error),
    ("E", t_help_and_unknown), ("E", t_legacy), ("E", t_concurrent),
    ("E", t_selftest), ("E", t_cdb_raw), ("E", t_doc_commands),
    ("F", t_probe_sym_string), ("F", t_probe_no_hit),
    ("F", t_report_frame), ("F", t_report_thread),
    ("F", t_ba_run), ("F", t_ba_report),
    ("F", t_interrupt_timeout), ("F", t_stdin_session),
    ("F", t_attach_name), ("F", t_crash_json), ("F", t_hang_json_cpu),
    ("F", t_watch_injection), ("F", t_app_negative),
    ("F", t_crash_dump_replay), ("F", t_step_mode_out),
    ("G", t_echo_strip_unit), ("G", t_utf8_chunk), ("G", t_deferred_warning),
    ("H", t_cond_breakpoint), ("H", t_on_hit_pairing),
    ("H", t_script_mode), ("H", t_script_conflict),
    ("H", t_noninvasive_attach), ("H", t_dump_mini),
    ("H", t_report_from_dump), ("H", t_report_max_limits),
    ("H", t_full_report), ("H", t_first_chance_cpp), ("H", t_sxe_modload),
    ("H", t_log_and_record), ("H", t_replay_json), ("H", t_hang_state),
    ("H", t_symbols_symchk),
    ("I", t_flag_smoke), ("I", t_flag_coverage),
    ("J", t_orphan_cleanup), ("J", t_parser_fuzz), ("J", t_perf_guard),
    ("K", t_probe_expr_sugar), ("K", t_source_context), ("K", t_bp_pass),
    ("K", t_extra_cmd), ("K", t_symserver_env),
    ("L", t_long_path_graceful), ("L", t_special_path), ("L", t_break_on_start),
    ("M", t_toolset_matrix), ("M", t_cdb_flag), ("M", t_x86_data_bp),
    ("N", t_arch_mismatch), ("N", t_dump_arch), ("N", t_dump_auto_debugger),
    ("N", t_report_debugger),
    ("O", t_arm64_rejected), ("O", t_session_line_bp), ("O", t_probe_line_bp),
    ("O", t_attach_name_x86), ("O", t_probe_explicit_cdb), ("O", t_probe_hits),
    ("O", t_probe_cli_timeout),
    ("P", t_parse_dx_unit), ("P", t_session_api_structs),
    ("P", t_inspect_cycle_tree), ("P", t_session_condition_bp),
    ("P", t_mcp_session), ("P", t_mcp_stdio_handshake),
    ("P", t_mcp_probe_loop), ("P", t_async_continue_snapshot),
    ("P", t_interrupt_recovers_thread),
    ("P", t_mcp_dump_roundtrip),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filter", default="")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()

    if args.no_build:
        def _ensure_existing():
            if not PROBE.exists():
                raise Skip("没有已编译的 probe.exe")
            return PROBE
        globals()["ensure_probe"] = _ensure_existing

    rows = []
    for group, fn in TESTS:
        name = fn.__name__[2:]
        if args.filter and args.filter not in name:
            continue
        start = time.time()
        try:
            fn()
            status, detail = "PASS", ""
        except Skip as exc:
            status, detail = "SKIP", str(exc)
        except AssertionError as exc:
            status, detail = "FAIL", str(exc)[:160]
        except Exception as exc:                      # 超时/解析异常都算失败
            status, detail = "FAIL", "%s: %s" % (type(exc).__name__, exc)
        rows.append((group, name, status, time.time() - start, detail))
        print("%-2s %-22s %-4s %6.1fs %s" % (group, name, status,
                                             time.time() - start, detail))

    total = len(rows)
    passed = sum(1 for r in rows if r[2] == "PASS")
    failed = [r for r in rows if r[2] == "FAIL"]
    skipped = sum(1 for r in rows if r[2] == "SKIP")
    print("\n%d 项：%d PASS / %d FAIL / %d SKIP" % (total, passed, len(failed), skipped))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
