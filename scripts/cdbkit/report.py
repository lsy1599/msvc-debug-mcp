"""调试报告：调用栈、watch、局部变量、线程、模块；Markdown / JSON。

默认裁剪（帧 12、线程 5、值 60 字符）是为了省 token；--full 解除。
"""

import re

DEFAULTS = {"frames": 12, "threads": 5, "modules": 10, "value_chars": 60}

FRAME_RE = re.compile(
    r"^\s*([0-9a-f]{2,3})\s+[0-9a-f`]{8,}\s+[0-9a-f`]{8,}\s+(\S+?)"
    r"(?:\+0x([0-9a-fA-F]+))?\s*(?:\[(.+?) @ (\d+)\])?\s*$")
# ~*k 的帧没有帧号列，只有 Child-SP / RetAddr / Call Site
FRAME_NONUM_RE = re.compile(
    r"^\s*[0-9a-f`]{8,}\s+[0-9a-f`]{8,}\s+(\S+?)(?:\+0x([0-9a-fA-F]+))?"
    r"\s*(?:\[(.+?) @ (\d+)\])?\s*$")
# 内联帧没有地址：29 (Inline Function) --------`--------  chain!invoke_main+0x22 [x.inl @ 78]
FRAME_INLINE_RE = re.compile(
    r"^\s*([0-9a-f]{2,3})\s+\(Inline Function\)\s+\S+\s+(\S+?)"
    r"(?:\+0x([0-9a-fA-F]+))?\s*(?:\[(.+?) @ (\d+)\])?\s*$")
LOCAL_RE = re.compile(r"^\s*[0-9a-f`]{8,}\s+(.*?)\s+([\w~]+)\s*=\s*(.+)$")
THREAD_RE = re.compile(r"Id:\s*[0-9a-f]+\.([0-9a-f]+)")
THREAD_INDEX_RE = re.compile(r"^([.#\s]*)(\d+)\s+Id:")
# lm 行：地址地址 模块名 [标志列] (符号状态) 路径
MODULE_RE = re.compile(
    r"^\s*[0-9a-f`]{8,}\s+[0-9a-f`]{8,}\s+(\S+)"
    r"(?:\s+([A-Za-z]{1,6}))?\s*(\([^)]*\))?\s*(.*?)\s*$")
EXC_CODE_RE = re.compile(r"ExceptionCode:\s*([0-9a-fA-F]+)\s*(?:\(([^)]*)\))?")
EXC_ADDR_RE = re.compile(r"ExceptionAddress:\s*([0-9a-f`]+)\s*(?:\(([^)]*)\))?")
ERROR_MARKS = ("couldn't resolve", "syntax error", "no symbols",
               "memory access error", "unable to", "bad pointer",
               "bad breakpoint", "symbol not a function", "unknown identifier",
               "invalid address", "error at '")


def clip(text, n):
    text = " ".join(str(text).split())
    if n and len(text) > n:
        return text[: max(1, n - 1)] + "…"
    return text


def parse_frames(text):
    frames = []
    for line in text.splitlines():
        m = FRAME_RE.match(line)
        inline = False
        if not m:
            m = FRAME_INLINE_RE.match(line)
            inline = True
        if not m:
            continue
        symbol = m.group(2)
        offset = m.group(3) or ""
        frames.append({
            "index": int(m.group(1), 16),
            "symbol": symbol,
            "text": symbol + ("+0x" + offset if offset else ""),
            "file": m.group(4) or "",
            "line": int(m.group(5)) if m.group(5) else None,
            "inline": inline,
        })
    return frames


def parse_locals(text):
    out = []
    for line in text.splitlines():
        m = LOCAL_RE.match(line)
        if not m:
            continue
        value = m.group(3).strip().split("*** WARNING:")[0].strip()
        out.append({"type": " ".join(m.group(1).split()),
                    "name": m.group(2),
                    "value": value})
    return out


def parse_threads(text):
    threads, cur = [], None
    for line in text.splitlines():
        m = THREAD_RE.search(line)
        if m and "Suspend:" in line:
            idx = THREAD_INDEX_RE.match(line)
            marks = idx.group(1) if idx else ""
            cur = {"id": m.group(1), "top": "",
                   "index": int(idx.group(2)) if idx else len(threads),
                   "current": "." in marks,
                   "event": "#" in marks}
            threads.append(cur)
            continue
        if cur and not cur["top"]:
            fm = FRAME_RE.match(line)
            if fm:
                symbol, offset = fm.group(2), fm.group(3) or ""
            else:
                fm = FRAME_NONUM_RE.match(line)
                if not fm:
                    continue
                symbol, offset = fm.group(1), fm.group(2) or ""
            cur["top"] = symbol + ("+0x" + offset if offset else "")
    return threads


def parse_modules(text):
    mods = []
    for line in text.splitlines():
        m = MODULE_RE.match(line)
        if not m:
            continue
        mods.append({"name": m.group(1),
                     "flags": m.group(2) or "",
                     "state": (m.group(3) or "").strip("()"),
                     "path": m.group(4) or ""})
    return mods


def parse_exception(text):
    code = EXC_CODE_RE.search(text)
    addr = EXC_ADDR_RE.search(text)
    return {
        "code": code.group(1) if code else "",
        "code_text": (code.group(2) or "") if code else "",
        "address": addr.group(1) if addr else "",
        "address_text": (addr.group(2) or "") if addr else "",
    }


def _looks_bad(text):
    """cdb 的报错只在行首（或结尾的 `error at '...'`），不能拿子串判，
    否则变量值里出现 "error" 字样就被当成取不到值。"""
    low = text.strip().lower()
    if not low:
        return False
    if any(low.startswith(mark) for mark in ERROR_MARKS):
        return True
    return " error at '" in low or low.endswith("not found")


GARBAGE = ("0xcccccccc", "0xdddddddd", "0xcdcdcdcd", "0xfeeefeee",
           "0xbaadf00d", "0xabababab")


def _is_garbage(value):
    """未初始化栈上的填充值，不该出现在"变化"里。"""
    return value.lower().startswith(GARBAGE)


def _strip_type(value, type_name):
    """`?? this` 的返回带类型前缀/指针展开，去掉它只留值。"""
    v = " ".join(str(value).split())
    for prefix in ("class ", "struct ", "union ", "enum "):
        if v.startswith(prefix):
            v = v[len(prefix):].strip()
            break
    t = (type_name or "").strip()
    if t and v.startswith(t):
        v = v[len(t):].strip()
    # 标量：`int 0n2` → `0n2`
    v = re.sub(r"^(?:unsigned |signed )?(?:int|long|short|char|bool|float|"
               r"double|__int64|wchar_t)\s+", "", v)
    # 指针被展开成 "0x... +0x000 __VFN_table : ..."，只留地址
    m = re.search(r"(0x[0-9a-f`]{8,})\s+\+0x", v)
    if m:
        return m.group(1)
    return v


def _guess_type(typed):
    """从 dx 输出猜类型；猜不准就留空，宁可空也不要错。"""
    first = typed.splitlines()[0].strip() if typed.strip() else ""
    if not first or _looks_bad(first) or " : " in first or "=" in first:
        return ""
    return clip(first, 40)


NOISE_KEYS = ("[<Raw View>]", "[capacity]", "[allocator]", "[comparator]",
              "[deleter]", "[ptr]", "[size]")
ELEMENT_RE = re.compile(r"^\s*\[(\d+|0x[0-9a-f]+)\]")
CHAR_RE = re.compile(r"^\s*\[\d+\]\s*[:=]\s*\d+ '[^']*'\s*$")


def expand(session, expr, max_lines=24, depth=3):
    """用 natvis 展开容器：返回清洗后的多行文本，标量或失败返回空串。"""
    try:
        raw = session.send("dx -r%d %s" % (depth, expr))
    except Exception:
        return ""
    lines = []
    for line in raw.splitlines():
        text = line.rstrip()
        if not text.strip() or text.startswith("quit:") or "NatVis" in text:
            continue
        text = re.sub(r"\s*\[Type:[^\]]*\]", "", text)   # 先去掉类型才好判形状
        if any(key in text for key in NOISE_KEYS):
            continue
        if CHAR_RE.match(text):          # std::string 内部的逐字符元素
            continue
        lines.append(text)
    if not lines or " : " not in lines[0]:
        return ""                      # 顶层没有 `名字 : 值` → 不是 natvis 容器
    if not any(ELEMENT_RE.match(text) for text in lines):
        return ""                      # 没有元素下标 → 不是容器
    out = []
    for text in lines:
        text = re.sub(r"\[\+0x[0-9a-f]+\]\s*", "", text)
        text = re.sub(r"\s+:\s+", " = ", text)
        out.append(text.rstrip())
    if len(out) > max_lines:
        out = out[:max_lines] + ["… 已截断（--full 看全部）"]
    return "\n".join(out)


def expand_struct(session, expr, max_lines=24):
    """非容器的自定义结构体：`dx -r1` 把字段列出来（Qt 类型除外，调用方过滤）。"""
    try:
        raw = session.send("dx -r1 " + expr)
    except Exception:
        return ""
    lines = []
    for line in raw.splitlines():
        text = line.rstrip()
        if not text.strip() or text.startswith("quit:") or "NatVis" in text:
            continue
        text = re.sub(r"\s*\[Type:[^\]]*\]", "", text)
        if any(key in text for key in NOISE_KEYS):
            continue
        if ELEMENT_RE.match(text):
            return ""                 # 是容器，交给 expand()
        lines.append(text)
    if len(lines) < 2:
        return ""
    out = []
    for text in lines:
        text = re.sub(r"\[\+0x[0-9a-f]+\]\s*", "", text)
        text = re.sub(r"\s+:\s+", " = ", text)
        out.append(text.rstrip())
    if len(out) > max_lines:
        out = out[:max_lines] + ["… 已截断（--full 看全部）"]
    return "\n".join(out)


def eval_watch(session, expr, limit, expand_lines=24, expand_depth=3):
    """取一个 watch 的值与类型；容器顺带展开元素。失败只影响这一条。"""
    item = {"expr": expr, "value": "", "type": "", "error": ""}
    real = expr.strip()
    while real.startswith("?"):
        real = real[1:].lstrip()
    if not real:
        item["error"] = "空表达式"
        return item
    try:
        raw = session.send("?? " + real)
    except Exception as exc:
        item["error"] = str(exc)
        return item
    if _looks_bad(raw):
        item["error"] = clip(raw, 120)
        return item
    try:
        typed = session.send("dx " + real)
        m = re.search(r"\[Type:\s*([^\]]+)\]", typed)
        item["type"] = m.group(1) if m else _guess_type(typed)
    except Exception:
        pass

    tree = expand(session, real, expand_lines, expand_depth)
    if not tree and item["type"] and not item["type"].startswith("Q"):
        tree = expand_struct(session, real, expand_lines)
        if tree:
            item["value"] = "{…}"
            item["expand"] = tree
            return item
    if tree:
        first = tree.splitlines()[0]
        m = re.match(r".*?=\s*(.+)$", first)
        item["value"] = clip(m.group(1) if m else first, limit)
        item["expand"] = tree
        return item

    value = _strip_type(raw.strip().splitlines()[0] if raw.strip() else "",
                        item["type"])
    if not value or "+0x" in value:
        value = "—"                   # 结构体没有 natvis：类型已在类型列，值留空
    item["value"] = "(未初始化)" if _is_garbage(value) else clip(value, limit)
    return item


def _safe(session, cmd):
    """目标可能已经退出：单条命令失败不影响整份报告。"""
    try:
        return session.send(cmd)
    except Exception:
        return ""


def collect(session, watches=None, limits=None, full=False):
    lim = dict(DEFAULTS)
    lim.update(limits or {})
    if full:
        lim.update({"frames": 400, "threads": 200, "modules": 400,
                    "value_chars": 1000})

    doc = {"exception": {}, "stack": [], "locals": [], "watches": [],
           "threads": [], "modules": []}

    doc["exception"] = parse_exception(_safe(session, ".exr -1"))

    # 注意：cdb 的计数参数默认按十六进制解析，必须写 0n<十进制>，
    # 否则 kn 13 会被当成 0x13=19 帧。这里一次多走一些，才能报出真实总帧数。
    walk = 2000 if full else 1000
    frames = parse_frames(_safe(session, "kn 0n%d" % walk))
    if not frames:
        # dump 里要先切到异常上下文
        _safe(session, ".ecxr")
        frames = parse_frames(_safe(session, "kn 0n%d" % walk))
    doc["frame_total"] = len(frames)
    doc["stack"] = frames[: lim["frames"]]

    doc["locals"] = parse_locals(_safe(session, "dv /t /v"))
    expand_lines = 200 if full else 24
    expand_depth = 5 if full else 3
    doc["watches"] = [eval_watch(session, e, lim["value_chars"], expand_lines,
                                 expand_depth)
                      for e in (watches or [])]

    threads = parse_threads(_safe(session, "~*k 2"))
    doc["thread_total"] = len(threads)
    doc["threads"] = threads[: lim["threads"]]

    mods = parse_modules(_safe(session, "lm"))
    doc["module_total"] = len(mods)
    doc["modules"] = mods[: lim["modules"]]

    if full:
        doc["registers"] = _safe(session, "r")
    return doc


# ---------- 渲染 ----------

def _cell(text):
    return str(text).replace("|", "\\|")


def read_source(doc, context=3, max_lines=40):
    """按当前帧的 file:line 读磁盘，给出一段带行号的源码。"""
    frame = None
    for f in (doc.get("stack") or []):
        if f.get("file") and f.get("line"):
            frame = f
            break
    if not frame:
        return None
    path, line = frame["file"], int(frame["line"])
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return {"file": path, "line": line, "error": str(exc)}
    start = max(1, line - context)
    end = min(len(lines), line + context)
    if end - start + 1 > max_lines:
        end = start + max_lines - 1
    return {"file": path, "line": line,
            "lines": [[n, lines[n - 1]] for n in range(start, end + 1)]}


def render_source(doc, markdown=False):
    src = doc.get("source")
    if not src:
        return []
    head = "源码 %s:%d" % (src["file"].replace("\\", "/"), src["line"])
    if src.get("error"):
        return ["", head, "  读不到：%s" % src["error"]]
    out = ["", head]
    for n, text in src["lines"]:
        mark = ">" if n == src["line"] else " "
        out.append("  %s%4d | %s" % (mark, n, text))
    return out


def render_markdown(doc, title="调试报告"):
    out = ["## %s" % title, ""]

    head = []
    if doc.get("target"):
        head.append("`%s`" % doc["target"].replace("\\", "/"))
    if doc.get("mode"):
        head.append(doc["mode"])
    head.append("栈 %d 帧" % len(doc.get("stack") or []))
    head.append("线程 %d" % (doc.get("thread_total") or 0))
    head.append("模块 %d" % (doc.get("module_total") or 0))
    if doc.get("thread") is not None:
        head.append("线程 #%d" % doc["thread"])
    if doc.get("frame") is not None:
        head.append("帧 #%d" % doc["frame"])
    out += [" · ".join(head), ""]

    exc = doc.get("exception") or {}
    if exc.get("code") or exc.get("address"):
        line = []
        if exc.get("code"):
            line.append("`0x%s` %s" % (exc["code"], exc.get("code_text", "")))
        if exc.get("address"):
            line.append("@ `%s` %s" % (exc["address"], exc.get("address_text", "")))
        out += ["**异常 " + " ".join(line).strip() + "**", ""]

    frames = doc.get("stack") or []
    total = doc.get("frame_total") or len(frames)
    if frames:
        out.append("### 调用栈 (%d/%d)" % (len(frames), total))
        out.append("```")
        for f in frames:
            loc = ""
            if f.get("file"):
                loc = "  %s:%s" % (f["file"].replace("\\", "/"), f["line"])
            out.append("#%02d %s%s%s" % (f["index"], f["text"], loc,
                                          "  (inline)" if f.get("inline") else ""))
        if total > len(frames):
            out.append("… 省略 %d 帧（--full 看全部）" % (total - len(frames)))
        out += ["```", ""]

    watches = doc.get("watches") or []
    if watches:
        out.append("### Watch")
        out.append("| 表达式 | 类型 | 值 |")
        out.append("|---|---|---|")
        for w in watches:
            value = w["value"] if not w.get("error") else "⚠ " + w["error"]
            out.append("| `%s` | %s | %s |" % (_cell(w["expr"]),
                                              _cell(w["type"]), _cell(value)))
        out.append("")
        for w in watches:
            if w.get("expand"):
                out += ["**`%s`** 展开：" % w["expr"], "```",
                        w["expand"], "```", ""]

    locals_ = doc.get("locals") or []
    if locals_:
        out.append("### 局部变量 (%d)" % len(locals_))
        out.append("| 变量 | 类型 | 值 |")
        out.append("|---|---|---|")
        for l in locals_:
            out.append("| %s | %s | %s |" % (_cell(l["name"]), _cell(l["type"]),
                                             _cell(l["value"])))
        out.append("")

    threads = doc.get("threads") or []
    if threads:
        out.append("### 线程 (%d/%d)" % (len(threads), doc.get("thread_total", len(threads))))
        out.append("| 线程 | 当前帧 |")
        out.append("|---|---|")
        for t in threads:
            out.append("| %s | %s |" % (t["id"], _cell(t["top"])))
        out.append("")

    mods = doc.get("modules") or []
    if mods:
        out.append("### 模块 (%d/%d)" % (len(mods), doc.get("module_total", len(mods))))
        out.append("| 模块 | 符号 |")
        out.append("|---|---|")
        for m in mods:
            label = m.get("state") or m.get("flags") or "—"
            out.append("| %s | %s |" % (m["name"], label))
        out.append("")

    if doc.get("registers"):
        out += ["### 寄存器", "```", doc["registers"].strip(), "```", ""]

    src = doc.get("source")
    if src:
        out.append("### 源码 %s:%d" % (src["file"].replace("\\", "/"), src["line"]))
        if src.get("error"):
            out += ["读不到：%s" % src["error"], ""]
        else:
            out += ["```"]
            for n, text in src["lines"]:
                out.append("%s%4d | %s" % (">" if n == src["line"] else " ", n, text))
            out += ["```", ""]

    for item in (doc.get("extra") or []):
        out += ["### 命令 `%s`" % item["cmd"], "```",
                (item.get("out") or "").strip(), "```", ""]

    return "\n".join(out).rstrip() + "\n"


def render_text(doc, title="调试报告"):
    """终端友好的对齐表格（无管道符），给 --format text 用。"""
    out = [title]

    head = []
    if doc.get("target"):
        head.append(doc["target"].replace("\\", "/"))
    if doc.get("mode"):
        head.append(doc["mode"])
    head.append("栈 %d 帧" % len(doc.get("stack") or []))
    head.append("线程 %d" % (doc.get("thread_total") or 0))
    head.append("模块 %d" % (doc.get("module_total") or 0))
    if doc.get("thread") is not None:
        head.append("线程 #%d" % doc["thread"])
    if doc.get("frame") is not None:
        head.append("帧 #%d" % doc["frame"])
    out.append("  " + " · ".join(head))

    exc = doc.get("exception") or {}
    if exc.get("code") or exc.get("address"):
        line = "异常"
        if exc.get("code"):
            line += " 0x%s %s" % (exc["code"], exc.get("code_text", ""))
        if exc.get("address"):
            line += " @ %s %s" % (exc["address"], exc.get("address_text", ""))
        out.append("  " + line.strip())

    frames = doc.get("stack") or []
    total = doc.get("frame_total") or len(frames)
    if frames:
        out += ["", "调用栈 (%d/%d)" % (len(frames), total)]
        for f in frames:
            loc = ""
            if f.get("file"):
                loc = "  %s:%s" % (f["file"].replace("\\", "/"), f["line"])
            out.append("  #%02d %s%s%s" % (f["index"], f["text"], loc,
                                              "  (inline)" if f.get("inline") else ""))
        if total > len(frames):
            out.append("  … 省略 %d 帧（--full 看全部）" % (total - len(frames)))

    watches = doc.get("watches") or []
    if watches:
        rows = []
        for w in watches:
            value = w["value"] if not w.get("error") else "⚠ " + w["error"]
            rows.append([w["expr"], w["type"] or "—", value])
        out += ["", "Watch"] + ["  " + s for s in _text_table(
            ["表达式", "类型", "值"], rows)]
        for w in watches:
            if w.get("expand"):
                out += ["", "  %s 展开：" % w["expr"]]
                out += ["    " + line for line in w["expand"].splitlines()]

    locals_ = doc.get("locals") or []
    if locals_:
        rows = [[l["name"], l["type"] or "—", l["value"]] for l in locals_]
        out += ["", "局部变量 (%d)" % len(locals_)] + [
            "  " + s for s in _text_table(["变量", "类型", "值"], rows)]

    threads = doc.get("threads") or []
    if threads:
        rows = [[t["id"], t["top"] or "—"] for t in threads]
        out += ["", "线程 (%d/%d)" % (len(threads), doc.get("thread_total", len(threads)))] + [
            "  " + s for s in _text_table(["线程", "当前帧"], rows)]

    mods = doc.get("modules") or []
    if mods:
        rows = [[m["name"], m.get("state") or m.get("flags") or "—"] for m in mods]
        out += ["", "模块 (%d/%d)" % (len(mods), doc.get("module_total", len(mods)))] + [
            "  " + s for s in _text_table(["模块", "符号"], rows)]

    if doc.get("registers"):
        out += ["", "寄存器", doc["registers"].strip()]

    src = doc.get("source")
    if src:
        out += ["", "源码 %s:%d" % (src["file"].replace("\\", "/"), src["line"])]
        if src.get("error"):
            out.append("  读不到：%s" % src["error"])
        else:
            for n, text in src["lines"]:
                out.append("  %s%4d | %s" % (">" if n == src["line"] else " ", n, text))

    for item in (doc.get("extra") or []):
        out += ["", "命令 %s" % item["cmd"]]
        out += ["  " + line for line in (item.get("out") or "").strip().splitlines()]

    return "\n".join(out).rstrip() + "\n"


def _disp_width(text):
    import unicodedata
    width = 0
    for ch in str(text):
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text, width):
    return str(text) + " " * max(0, width - _disp_width(text))


def _text_table(headers, rows):
    widths = []
    for i, head in enumerate(headers):
        width = _disp_width(head)
        for row in rows:
            width = max(width, _disp_width(row[i]))
        widths.append(width)
    lines = ["  ".join(_pad(h, widths[i]) for i, h in enumerate(headers)).rstrip(),
             "  ".join("-" * widths[i] for i in range(len(headers)))]
    for row in rows:
        lines.append("  ".join(_pad(c, widths[i]) for i, c in enumerate(row)).rstrip())
    return lines


def render_summary(doc):
    exc = doc.get("exception") or {}
    parts = []
    if exc.get("code"):
        parts.append("异常 0x%s" % exc["code"])
    parts.append("栈 %d 帧" % len(doc.get("stack") or []))
    if doc.get("watches"):
        parts.append("watch %d 项" % len(doc["watches"]))
    if doc.get("locals"):
        parts.append("局部 %d 个" % len(doc["locals"]))
    parts.append("线程 %d" % (doc.get("thread_total") or 0))
    return " · ".join(parts)


# ---------- 单步 ----------

STEP_CMD = {"over": "p", "into": "t", "out": "gu"}


def location(session):
    frames = parse_frames(session.send("kn 1"))
    return frames[0] if frames else None


def run_steps(session, mode="over", count=20, watches=None, value_chars=60):
    rows, prev = [], {}
    cmd = STEP_CMD.get(mode, "p")
    for i in range(count):
        loc = location(session)
        locals_ = parse_locals(session.send("dv /t /v"))
        current = {l["name"]: l for l in locals_}
        changed = [l for name, l in current.items()
                   if prev.get(name, {}).get("value") != l["value"]
                   and not _is_garbage(l["value"])]
        row = {"step": i, "frame": loc, "locals": locals_,
               "changed": [] if i == 0 else changed,
               "watches": [eval_watch(session, e, value_chars)
                           for e in (watches or [])]}
        rows.append(row)
        prev = current
        try:
            session.send(cmd)
        except Exception:
            break
    return rows


def _changes_text(row, limit=5):
    items = row.get("changed") or []
    text = "  ".join("%s=%s" % (l["name"], clip(l["value"], 30))
                     for l in items[:limit])
    if len(items) > limit:
        text += "  … +%d" % (len(items) - limit)
    return text or "—"


def _loc_text(loc):
    """终端里没必要每行重复完整路径：文件名:行号 + 短函数名。"""
    if not loc:
        return "?"
    head = ""
    if loc.get("file"):
        head = loc["file"].replace("\\", "/").rsplit("/", 1)[-1]
        head += ":%s" % loc.get("line")
    symbol = (loc.get("text") or "").split("!")[-1]
    if "::" in symbol:
        symbol = symbol.split("::")[-1]
    return (head + "  " + symbol).strip()


def render_steps_text(rows, title="单步跟踪"):
    out = [title]

    table = []
    for r in rows:
        table.append([str(r["step"]), _loc_text(r.get("frame")), _changes_text(r)])
    if table:
        out += [""] + ["  " + s for s in _text_table(["#", "位置", "变化"], table)]

    exprs = []
    for r in rows:
        for w in r["watches"]:
            if w["expr"] not in exprs:
                exprs.append(w["expr"])
    if exprs:
        table = []
        for r in rows:
            values = {w["expr"]: (w["value"] if not w.get("error") else "⚠")
                      for w in r["watches"]}
            table.append([str(r["step"])] + [values.get(e, "") for e in exprs])
        out += ["", "Watch 变化"] + ["  " + s for s in
                                     _text_table(["步"] + exprs, table)]

    return "\n".join(out).rstrip() + "\n"


def render_steps(rows, title="单步跟踪"):
    out = ["## %s" % title, "", "| # | 位置 | 变化 |", "|---|---|---|"]
    for r in rows:
        loc = r.get("frame") or {}
        where = loc.get("text", "")
        if loc.get("file"):
            where += "  %s:%s" % (loc["file"].replace("\\", "/"), loc["line"])
        changed = _changes_text(r)
        out.append("| %d | `%s` | %s |" % (r["step"], _cell(where), _cell(changed)))
    watch_exprs = []
    for r in rows:
        for w in r["watches"]:
            if w["expr"] not in watch_exprs:
                watch_exprs.append(w["expr"])
    if watch_exprs:
        out += ["", "### Watch 变化", "",
                "| 步 | " + " | ".join("`%s`" % e for e in watch_exprs) + " |",
                "|---|" + "---|" * len(watch_exprs)]
        for r in rows:
            values = {w["expr"]: (w["value"] if not w.get("error") else "⚠")
                      for w in r["watches"]}
            out.append("| %d | %s |" % (r["step"],
                                        " | ".join(_cell(values.get(e, ""))
                                                   for e in watch_exprs)))
    return "\n".join(out).rstrip() + "\n"
