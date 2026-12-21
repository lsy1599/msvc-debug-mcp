"""按表达式展开对象树：natvis / PDB 布局 / Qt walker / 分页与环检测。

返回稳定 JSON 节点，不把 cdb 原文交给调用方。
"""

import re

from . import report

ADDR_RE = re.compile(r"0x[0-9a-fA-F`]{4,}")
TYPE_RE = re.compile(r"\[Type:\s*(.*)\]\s*$")
DX_LINE_RE = re.compile(
    r"^(?P<indent>\s*)"
    r"(?:\[\+0x(?P<off>[0-9a-fA-F]+)\]\s+)?"
    r"(?P<name>\[[^\]]+\]|[^\s:][^:]*?)?"
    r"\s*(?::\s*(?P<value>.*?))?"
    r"\s*(?:\[Type:\s*(?P<type>.*)\])?\s*$"
)
DT_FIELD_RE = re.compile(
    r"^\s*\+0x(?P<off>[0-9a-fA-F]+)\s+(?P<name>\S+)\s+:\s+(?P<type>.+?)\s*$"
)
SIZE_RE = re.compile(r"size\s*=\s*(0x[0-9a-fA-F]+|0n\d+|\d+)", re.I)
INDEX_RE = re.compile(r"^\[(\d+|0x[0-9a-fA-F]+)\]$")
SKIP_NAMES = ("[<Raw View>]", "[capacity]", "[allocator]", "[comparator]",
              "[deleter]", "[ptr]", "[size]")

SCALAR_TYPES = (
    "int", "long", "short", "char", "bool", "float", "double",
    "unsigned", "signed", "__int64", "wchar_t", "char16_t", "char32_t",
    "HRESULT", "DWORD", "WORD", "BYTE", "UINT", "INT", "BOOL",
    "int64", "uint64", "int32", "uint32", "size_t", "intptr_t",
)

STRING_TYPES = (
    "std::basic_string<char", "std::string", "string",
    "std::basic_string<wchar_t", "std::wstring", "wstring",
    "char *", "wchar_t *", "char*", "wchar_t*",
)


def canon_addr(text):
    if not text:
        return ""
    m = ADDR_RE.search(str(text).replace("`", ""))
    if not m:
        return ""
    raw = m.group(0).replace("`", "").lower()
    try:
        return "0x%x" % int(raw, 16)
    except ValueError:
        return raw


def parse_number(text):
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    if s.lower().startswith("0n"):
        try:
            return int(s[2:], 10)
        except ValueError:
            return None
    if s.lower().startswith("0x"):
        try:
            return int(s.replace("`", ""), 16)
        except ValueError:
            return None
    try:
        return int(s, 10)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            return None


def _strip_type_suffix(value):
    if not value:
        return ""
    return TYPE_RE.sub("", value).strip()


def parse_dx(text):
    """把 dx 输出解析成树。解析失败返回 None。"""
    rows = []
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("quit:"):
            continue
        if "NatVis" in line:
            continue
        m = DX_LINE_RE.match(line)
        if not m:
            continue
        name = (m.group("name") or "").strip()
        value = _strip_type_suffix(m.group("value") or "")
        typ = (m.group("type") or "").strip()
        indent = len(m.group("indent").replace("\t", "    "))
        if not name and not value and not typ:
            continue
        rows.append({
            "indent": indent,
            "offset": m.group("off") or "",
            "name": name,
            "value": value,
            "type": typ,
        })
    if not rows:
        return None
    root = dict(rows[0])
    root["children"] = []
    stack = [(root["indent"], root)]
    for row in rows[1:]:
        node = dict(row)
        node["children"] = []
        while len(stack) > 1 and row["indent"] <= stack[-1][0]:
            stack.pop()
        stack[-1][1]["children"].append(node)
        stack.append((row["indent"], node))
    return root


def parse_dt_fields(text):
    fields = []
    for line in (text or "").splitlines():
        m = DT_FIELD_RE.match(line)
        if m:
            fields.append({
                "offset": int(m.group("off"), 16),
                "name": m.group("name"),
                "type": m.group("type").strip(),
            })
    return fields


def _looks_scalar(typ, value):
    t = (typ or "").strip()
    if not t:
        v = (value or "").strip()
        return bool(v) and (v[:1].isdigit() or v.startswith(("0x", "0n", "-", "'")))
    low = t.lower()
    if low.endswith("*") or low.endswith("&"):
        return False
    if any(low == s or low.startswith(s + " ") or low.startswith(s + "<")
           for s in ("std::vector", "std::map", "std::set", "std::list",
                     "std::deque", "std::unordered")):
        return False
    return any(s.lower() in low for s in SCALAR_TYPES) and "<" not in t


def _norm_type(typ):
    t = (typ or "").strip()
    while t.endswith("&"):
        t = t[:-1].strip()
    return t


def _is_ptr(typ):
    return _norm_type(typ).endswith("*")


def _is_string_type(typ):
    t = _norm_type(typ)
    if t.endswith("*"):
        t = t[:-1].strip()
    return (t.startswith("std::basic_string<char")
            or t.startswith("std::basic_string<wchar_t")
            or t in ("std::string", "std::wstring", "QString", "QByteArray",
                     "char", "wchar_t"))


def _child_expr(parent, child_name, parent_type):
    name = (child_name or "").strip()
    if INDEX_RE.match(name):
        return "%s[%s]" % (parent, name[1:-1])
    if _is_ptr(parent_type):
        return "%s->%s" % (parent, name)
    return "%s.%s" % (parent, name)


def _node(name="", typ="", value="", address="", kind="opaque", **extra):
    out = {
        "name": name,
        "type": typ,
        "value": value,
        "address": address,
        "kind": kind,
        "children": extra.pop("children", []),
    }
    out.update(extra)
    return out


def _send(session, cmd):
    try:
        return session.send(cmd)
    except Exception as exc:
        return "error: %s" % exc


def _eval_addr(session, expr):
    raw = _send(session, "?? &(" + expr + ")")
    if report._looks_bad(raw):
        raw = _send(session, "? @@(&(" + expr + "))")
    return canon_addr(raw)


def _dx(session, expr, depth):
    return _send(session, "dx -r%d %s" % (max(0, int(depth)), expr))


def _type_of(session, expr):
    raw = _dx(session, expr, 0)
    m = TYPE_RE.search(raw or "")
    if m:
        return m.group(1).strip(), raw
    raw2 = _send(session, "?? " + expr)
    return "", raw2


class Inspector(object):
    def __init__(self, session, depth=3, max_items=24, offset=0):
        self.session = session
        self.depth = max(0, int(depth))
        self.max_items = max(1, int(max_items))
        self.offset = max(0, int(offset))
        self.seen = set()

    def inspect(self, expr):
        expr = (expr or "").strip()
        if not expr:
            return _node(error="空表达式", kind="error")
        raw = _dx(self.session, expr, self.depth)
        tree = parse_dx(raw)
        if tree and (tree.get("type") or tree.get("children")):
            return self._from_parsed(expr, expr, tree, self.depth)
        return self._walk(expr, expr, self.depth)

    def _from_parsed(self, expr, name, tree, depth):
        typ = (tree.get("type") or "").strip()
        value = report.clip(tree.get("value") or "", 120)
        if _is_string_type(typ) or typ in ("QString",):
            return self._string(expr, name, typ, value, "")
        tplain = _norm_type(typ)
        if tplain.startswith(("QList", "QVector", "QQueue", "QStack", "QMap", "QHash")):
            return self._walk(expr, name, depth)
        if _is_ptr(typ):
            return self._walk(expr, name, depth)
        if tree.get("children") and self._is_container(tree, typ):
            return self._container_from_tree(expr, name, typ, value, tree, depth)
        if _looks_scalar(typ, value) and not tree.get("children"):
            return _node(name=name, typ=typ, value=value, kind="scalar")
        children = []
        truncated = False
        fields = [c for c in (tree.get("children") or [])
                  if (c.get("name") or "") not in SKIP_NAMES]
        field_cap = max(self.max_items, 64)
        if len(fields) > field_cap:
            fields = fields[:field_cap]
            truncated = True
        for child in fields:
            cname = (child.get("name") or "").strip()
            if not cname or cname.startswith("[<"):
                continue
            cexpr = _child_expr(expr, cname, typ)
            if depth > 0 and (child.get("children") or not _looks_scalar(
                    child.get("type"), child.get("value"))):
                walked = self._from_parsed(cexpr, cname, child, depth - 1)
            elif depth > 0:
                walked = _node(name=cname, typ=child.get("type") or "",
                               value=child.get("value") or "", kind="scalar")
            else:
                walked = _node(name=cname, typ=child.get("type") or "",
                               value=child.get("value") or "",
                               kind="opaque", truncated=True)
                truncated = True
            if child.get("offset"):
                walked["offset"] = int(child["offset"], 16)
            children.append(walked)
        kind = "struct" if children else (
            "scalar" if _looks_scalar(typ, value) else "opaque")
        node = _node(name=name, typ=typ, value=value or ("{…}" if children else "—"),
                     kind=kind, children=children)
        if truncated:
            node["truncated"] = True
        return node

    def _container_from_tree(self, expr, name, typ, value, tree, depth):
        size = parse_number((SIZE_RE.search(tree.get("value") or value or "")
                             or [None, None])[1] if SIZE_RE.search(
                                 tree.get("value") or value or "") else None)
        items = [c for c in (tree.get("children") or [])
                 if INDEX_RE.match(c.get("name") or "")]
        if size is None:
            size = len(items)
        start = self.offset
        end = min(size, start + self.max_items) if size is not None else start + self.max_items
        children = []
        truncated = False
        sliced = items[start:end]
        if start > 0 or (size is not None and end < size) or len(items) > len(sliced):
            truncated = True
        for child in sliced:
            cname = child.get("name") or ""
            idx = cname[1:-1] if INDEX_RE.match(cname) else cname
            cexpr = "%s[%s]" % (expr, idx)
            if child.get("children") or not _looks_scalar(child.get("type"), child.get("value")):
                children.append(self._from_parsed(cexpr, cname, child, max(depth - 1, 0)))
            else:
                children.append(_node(name=cname, typ=child.get("type") or "",
                                      value=child.get("value") or "", kind="scalar"))
        node = _node(name=name, typ=typ or tree.get("type") or "",
                     value=tree.get("value") or value, kind="container",
                     children=children, size=size, offset=start)
        if truncated:
            node["truncated"] = True
        return node

    def _walk(self, expr, name, depth):
        raw = _dx(self.session, expr, 1 if depth > 0 else 0)
        tree = parse_dx(raw)
        typ = (tree.get("type") if tree else "") or ""
        value = (tree.get("value") if tree else "") or ""
        if not typ:
            typ, typed = _type_of(self.session, expr)
            if not tree and report._looks_bad(typed or raw):
                return _node(name=name, typ=typ, value="", kind="error",
                             error=report.clip((typed or raw or "").strip(), 160))
        addr = _eval_addr(self.session, expr)
        value = report.clip(value, 120)

        if _is_ptr(typ):
            pointed = canon_addr(value)
            if pointed and pointed != "0x0" and pointed in self.seen:
                return _node(name=name, typ=typ, value=value, address=pointed,
                             kind="cycle", cycle=True)
            if pointed and pointed != "0x0":
                self.seen.add(pointed)
            node = _node(name=name, typ=typ, value=value or "nullptr",
                         address=pointed or addr, kind="pointer")
            if not pointed or pointed == "0x0" or depth <= 0:
                if depth <= 0 and tree and tree.get("children"):
                    node["truncated"] = True
                return node
            node["children"] = self._fields(expr, typ, tree, depth - 1)
            if tree and tree.get("offset"):
                node["offset"] = int(tree["offset"], 16)
            return node

        if _is_string_type(typ) or (typ or "").strip() in ("QString",):
            return self._string(expr, name, typ, value, addr)

        tplain = _norm_type(typ)
        if tplain.startswith(("QList", "QVector", "QQueue", "QStack")):
            qt = self._qt_list(expr, name, typ, addr, depth)
            if qt:
                return qt
        if tplain.startswith("QMap") or tplain.startswith("QHash"):
            qt = self._qt_map(expr, name, typ, addr, depth)
            if qt:
                return qt
        if tplain == "QByteArray":
            qt = self._qt_bytearray(expr, name, typ, addr)
            if qt:
                return qt

        if tree and self._is_container(tree, typ):
            return self._container(expr, name, typ, value, addr, tree, depth)

        if _looks_scalar(typ, value):
            return _node(name=name, typ=typ, value=value, address=addr,
                         kind="scalar")

        if tree and tree.get("children"):
            return self._struct_from_dx(expr, name, typ, value, addr, tree, depth)

        if depth <= 0:
            node = _node(name=name, typ=typ, value=value or "—", address=addr,
                         kind="opaque")
            node["truncated"] = True
            return node

        dt = parse_dt_fields(_send(self.session, "dt @@(&(" + expr + "))"))
        if dt:
            return self._struct_from_dt(expr, name, typ, value, addr, dt, depth)

        inferred = self._infer_container(expr, name, typ, value, addr, depth)
        if inferred:
            return inferred

        return _node(name=name, typ=typ, value=value or "—", address=addr,
                     kind="opaque")

    def _fields(self, expr, typ, tree, depth):
        children = []
        fields = [c for c in ((tree or {}).get("children") or [])
                  if (c.get("name") or "") not in SKIP_NAMES]
        field_cap = max(self.max_items, 64)
        if len(fields) > field_cap:
            fields = fields[:field_cap]
        for child in fields:
            cname = (child.get("name") or "").strip()
            if not cname or cname.startswith("[<"):
                continue
            cexpr = _child_expr(expr, cname, typ)
            if depth > 0:
                walked = self._walk(cexpr, cname, depth)
            else:
                walked = _node(name=cname, typ=child.get("type") or "",
                               value=child.get("value") or "",
                               kind="scalar" if _looks_scalar(
                                   child.get("type"), child.get("value"))
                               else "opaque",
                               truncated=True)
            if child.get("offset"):
                walked["offset"] = int(child["offset"], 16)
            children.append(walked)
        return children

    def _is_container(self, tree, typ):
        t = _norm_type(typ or tree.get("type") or "")
        heads = ("std::vector", "std::map", "std::set", "std::list",
                 "std::deque", "std::unordered_map", "std::unordered_set",
                 "std::array", "std::queue", "std::stack", "std::multimap",
                 "std::multiset")
        if any(t.startswith(h) for h in heads):
            return True
        if re.search(r"\[\d+\]$", t):
            return True
        val = tree.get("value") or ""
        if SIZE_RE.search(val) and "pair<" not in t:
            return True
        names = [c.get("name") or "" for c in tree.get("children") or []]
        return any(INDEX_RE.match(n) for n in names) and "pair<" not in t

    def _container(self, expr, name, typ, value, addr, tree, depth):
        size = parse_number((SIZE_RE.search(tree.get("value") or value or "")
                             or [None, None])[1] if SIZE_RE.search(
                                 tree.get("value") or value or "") else None)
        items = [c for c in (tree.get("children") or [])
                 if INDEX_RE.match(c.get("name") or "")]
        if size is None:
            size = len(items)
        start = self.offset
        end = min(size, start + self.max_items) if size is not None else start + self.max_items
        children = []
        truncated = False
        if items:
            sliced = items[start:end]
            if start > 0 or (size is not None and end < size) or len(items) > len(sliced):
                truncated = True
            for child in sliced:
                cname = child.get("name") or ""
                idx = cname[1:-1] if INDEX_RE.match(cname) else cname
                cexpr = "%s[%s]" % (expr, idx)
                if depth > 0:
                    children.append(self._walk(cexpr, cname, depth - 1))
                else:
                    children.append(_node(
                        name=cname, typ=child.get("type") or "",
                        value=child.get("value") or "", kind="scalar",
                        truncated=True))
        else:
            # dx 没给出元素时，按下标逐个取
            if size is None:
                size = 0
            if end < (size or 0) or start > 0:
                truncated = True
            for i in range(start, end):
                cexpr = "%s[%d]" % (expr, i)
                if depth > 0:
                    children.append(self._walk(cexpr, "[%d]" % i, depth - 1))
                else:
                    children.append(_node(name="[%d]" % i, truncated=True,
                                          kind="opaque"))
        node = _node(name=name, typ=typ or tree.get("type") or "",
                     value=tree.get("value") or value, address=addr,
                     kind="container", children=children, size=size,
                     offset=start)
        if truncated:
            node["truncated"] = True
        return node

    def _from_dx_child(self, expr, name, child, depth):
        kids = child.get("children") or []
        typ = child.get("type") or ""
        value = child.get("value") or ""
        if depth <= 0 or (not kids and _looks_scalar(typ, value)):
            kind = "scalar" if _looks_scalar(typ, value) else "opaque"
            node = _node(name=name, typ=typ, value=value, kind=kind)
            if kids and depth <= 0:
                node["truncated"] = True
            return node
        return self._walk(expr, name, depth)

    def _struct_from_dx(self, expr, name, typ, value, addr, tree, depth):
        children = []
        truncated = False
        fields = [c for c in (tree.get("children") or [])
                  if (c.get("name") or "") not in SKIP_NAMES]
        field_cap = max(self.max_items, 64)
        if len(fields) > field_cap:
            fields = fields[:field_cap]
            truncated = True
        for child in fields:
            cname = (child.get("name") or "").strip()
            if not cname or cname.startswith("[<"):
                continue
            cexpr = _child_expr(expr, cname, typ)
            if depth > 0:
                walked = self._walk(cexpr, cname, depth - 1)
                if child.get("offset"):
                    walked["offset"] = int(child["offset"], 16)
                children.append(walked)
            else:
                children.append(_node(name=cname, typ=child.get("type") or "",
                                      value=child.get("value") or "",
                                      kind="opaque", truncated=True))
                truncated = True
        node = _node(name=name, typ=typ or tree.get("type") or "",
                     value=value or "{…}", address=addr, kind="struct",
                     children=children)
        if truncated:
            node["truncated"] = True
        return node

    def _struct_from_dt(self, expr, name, typ, value, addr, fields, depth):
        children = []
        truncated = False
        field_cap = max(self.max_items, 64)
        use = fields[:field_cap]
        if len(fields) > len(use):
            truncated = True
        for field in use:
            cexpr = _child_expr(expr, field["name"], typ)
            if depth > 0:
                walked = self._walk(cexpr, field["name"], depth - 1)
            else:
                walked = _node(name=field["name"], typ=field["type"],
                               kind="opaque", truncated=True)
                truncated = True
            walked["offset"] = field["offset"]
            if not walked.get("type"):
                walked["type"] = field["type"]
            children.append(walked)
        node = _node(name=name, typ=typ, value=value or "{…}", address=addr,
                     kind="struct", children=children)
        if truncated:
            node["truncated"] = True
        return node

    def _deref(self, expr, typ, value, depth):
        addr = canon_addr(value)
        if not addr or addr in ("0x0",):
            return _node(name="*", value="nullptr", kind="scalar")
        inner = typ[:-1].strip() if typ.endswith("*") else typ
        if inner.endswith("&"):
            inner = inner[:-1].strip()
        target = "*(%s*)%s" % (inner, addr) if inner else "*(void**)%s" % addr
        try:
            return self._walk(target, "*", depth)
        except Exception as exc:
            return _node(name="*", address=addr, kind="error", error=str(exc))

    def _string(self, expr, name, typ, value, addr):
        text = ""
        size = None
        raw = _dx(self.session, expr, 1)
        tree = parse_dx(raw)
        if tree:
            quoted = tree.get("value") or ""
            m = re.search(r'"(.*)"', quoted)
            if m:
                text = m.group(1)
            for child in tree.get("children") or []:
                if (child.get("name") or "") == "[size]":
                    size = parse_number(child.get("value"))
        if not text:
            m = re.search(r'"(.*)"', raw or "")
            if m:
                text = m.group(1)
        if not text and ((typ or "").strip() == "QString"):
            qs = self._qt_string(expr, name, typ, addr)
            if qs:
                return qs
        if not text and "char" in (typ or "") and "*" in (typ or ""):
            ptr = canon_addr(value) or addr
            if ptr and ptr != "0x0":
                cmd = "du %s" % ptr if "wchar_t" in (typ or "") else "da %s" % ptr
                mem = _send(self.session, cmd)
                m = re.search(r'"(.*)"', mem or "")
                if m:
                    text = m.group(1)
        if not text:
            text = value
        text = report.clip(text, 200)
        node = _node(name=name, typ=typ, value=text, address=addr, kind="string")
        if size is not None:
            node["size"] = size
        return node

    def _qt_string(self, expr, name, typ, addr):
        size = _send(self.session, "?? ((" + expr + ").d->size)")
        n = parse_number((size or "").strip().splitlines()[0] if size else "")
        if n is None or n < 0 or n > 10 * 1024 * 1024:
            return None
        # Qt5: data 在 d + d->offset；失败再试 d 后面紧跟的 UTF-16
        data = _send(self.session, "? @@((char*)(" + expr + ").d + (" + expr + ").d->offset)")
        ptr = canon_addr(data)
        if not ptr:
            base = _send(self.session, "?? (" + expr + ").d")
            ptr = canon_addr(base)
            if ptr:
                ptr = "0x%x" % (int(ptr, 16) + 24)
        if not ptr:
            return None
        raw = _send(self.session, "du %s L%x" % (ptr, min(n, 200) + 1))
        m = re.search(r'"(.*)"', raw or "")
        text = m.group(1) if m else report.clip(raw, 200)
        return _node(name=name, typ=typ or "QString", value=text, address=addr,
                     kind="string", size=n, inferred=True)

    def _qt_list(self, expr, name, typ, addr, depth):
        begin = parse_number(_first_line(_send(self.session, "?? (" + expr + ").d->begin")))
        end = parse_number(_first_line(_send(self.session, "?? (" + expr + ").d->end")))
        if begin is None or end is None or end < begin or (end - begin) > 10 * 1024 * 1024:
            return None
        size = end - begin
        start = self.offset
        stop = min(size, start + self.max_items)
        children = []
        for i in range(start, stop):
            cexpr = "(%s).d->array[%d]" % (expr, begin + i)
            if depth > 0:
                children.append(self._walk(cexpr, "[%d]" % i, depth - 1))
            else:
                children.append(_node(name="[%d]" % i, truncated=True, kind="opaque"))
        node = _node(name=name, typ=typ, value="{ size=%d }" % size, address=addr,
                     kind="container", children=children, size=size,
                     offset=start, inferred=True)
        if start > 0 or stop < size:
            node["truncated"] = True
        return node

    def _qt_map(self, expr, name, typ, addr, depth):
        size_raw = _first_line(_send(self.session, "?? (" + expr + ").d->size"))
        size = parse_number(size_raw)
        if size is None:
            return None
        # 没有可靠下标时退回 dx 字段，并标明推断
        tree = parse_dx(_dx(self.session, expr, 1))
        node = _node(name=name, typ=typ, value="{ size=%d }" % size, address=addr,
                     kind="container", size=size, inferred=True)
        if tree:
            kids = []
            for child in (tree.get("children") or [])[:self.max_items]:
                kids.append(_node(name=child.get("name") or "",
                                  typ=child.get("type") or "",
                                  value=child.get("value") or "",
                                  kind="opaque"))
            node["children"] = kids
            if size > len(kids):
                node["truncated"] = True
        return node

    def _qt_bytearray(self, expr, name, typ, addr):
        size = parse_number(_first_line(_send(self.session, "?? (" + expr + ").d->size")))
        if size is None:
            return None
        raw = _send(self.session, "dx -r1 " + expr)
        m = re.search(r'"([^"]*)"', raw or "")
        text = m.group(1) if m else ""
        return _node(name=name, typ=typ or "QByteArray", value=text, address=addr,
                     kind="string", size=size, inferred=True)

    def _infer_container(self, expr, name, typ, value, addr, depth):
        """无 natvis 时：若同时有 begin/end 或 size+data，按推断展开。"""
        fields = parse_dt_fields(_send(self.session, "dt @@(&(" + expr + "))"))
        names = {f["name"] for f in fields}
        begin_name = next((n for n in ("begin", "_Myfirst", "_Begin", "first")
                           if n in names), None)
        end_name = next((n for n in ("end", "_Mylast", "_End", "last")
                         if n in names), None)
        size_name = next((n for n in ("size", "_Mysize", "count", "length")
                          if n in names), None)
        data_name = next((n for n in ("data", "_Myfirst", "ptr", "items", "array")
                          if n in names), None)
        size = None
        if begin_name and end_name:
            b = canon_addr(_first_line(_send(
                self.session, "?? (" + expr + ")." + begin_name)))
            e = canon_addr(_first_line(_send(
                self.session, "?? (" + expr + ")." + end_name)))
            if b and e:
                elem = 1
                try:
                    size = (int(e, 16) - int(b, 16)) // max(elem, 1)
                except ValueError:
                    size = None
        if size is None and size_name:
            size = parse_number(_first_line(_send(
                self.session, "?? (" + expr + ")." + size_name)))
        if size is None or size < 0 or size > 10 * 1024 * 1024:
            return None
        if not data_name and not begin_name:
            return None
        start = self.offset
        stop = min(size, start + self.max_items)
        children = []
        base = begin_name or data_name
        for i in range(start, stop):
            cexpr = "((%s).%s)[%d]" % (expr, base, i)
            if depth > 0:
                children.append(self._walk(cexpr, "[%d]" % i, depth - 1))
            else:
                children.append(_node(name="[%d]" % i, truncated=True, kind="opaque"))
        node = _node(name=name, typ=typ, value="{ size=%d }" % size, address=addr,
                     kind="container", children=children, size=size,
                     offset=start, inferred=True)
        if start > 0 or stop < size:
            node["truncated"] = True
        return node


def _first_line(text):
    if not text:
        return ""
    return text.strip().splitlines()[0]


def inspect(session, expr, depth=3, max_items=24, offset=0):
    return Inspector(session, depth=depth, max_items=max_items,
                     offset=offset).inspect(expr)
