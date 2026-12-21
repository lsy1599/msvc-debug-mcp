#!/usr/bin/env python3
"""MSVC cdb 调试 MCP server（stdio JSON-RPC）。

日志只写 stderr，stdout 专供协议。一次只持有一个 DebugSession。
"""

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from cdbkit.debug import DebugError, DebugSession  # noqa: E402

PROTOCOL = "2024-11-05"
SERVER_NAME = "msvc-cdb-debug"
SERVER_VERSION = "1.0.0"

SESSION = DebugSession()


def _log(msg):
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def _tool(name, description, properties, required=None):
    schema = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    _tool("debug_launch",
          "启动目标并停在初始断点。之后用其它工具下断、继续、查看。",
          {"exe": {"type": "string", "description": "exe 绝对路径"},
           "args": {"type": "array", "items": {"type": "string"}},
           "sym": {"type": "array", "items": {"type": "string"}},
           "cdb": {"type": "string"},
           "timeout": {"type": "number"},
           "source_path": {"type": "string"},
           "debug_heap": {"type": "boolean"},
           "reload": {"type": "array", "items": {"type": "string"}}},
          ["exe"]),
    _tool("debug_attach",
          "附加到正在运行的进程。看完用 debug_close(kill=false) 分离。",
          {"pid": {"type": "integer"},
           "name": {"type": "string"},
           "sym": {"type": "array", "items": {"type": "string"}},
           "cdb": {"type": "string"},
           "timeout": {"type": "number"},
           "noninvasive": {"type": "boolean"}}),
    _tool("debug_open_dump",
          "打开 dump 回看。会自动 .ecxr。",
          {"path": {"type": "string"},
           "sym": {"type": "array", "items": {"type": "string"}},
           "cdb": {"type": "string"},
           "timeout": {"type": "number"},
           "source_path": {"type": "string"}},
          ["path"]),
    _tool("debug_close",
          "结束会话。launch 默认杀掉目标；attach 可传 kill=false 分离。",
          {"kill": {"type": "boolean"}}),
    _tool("debug_status",
          "当前是否停住、线程/帧、位置、符号是否加载。",
          {}),
    _tool("debug_reload",
          "强制加载模块符号。模块名必须带扩展名，例如 app.exe / demo.dll。",
          {"modules": {"type": "array", "items": {"type": "string"}}}),
    _tool("debug_break",
          "下断点。location 可以是 app!func 或 file.cpp:12。"
          "condition 写 C++ 表达式，例如 g_sink >= 6。"
          "data 写数据断点，例如 w4 app!counter。",
          {"location": {"type": "string"},
           "condition": {"type": "string"},
           "data": {"type": "string"},
           "pass_count": {"type": "integer"},
           "reload": {"type": "array", "items": {"type": "string"}}}),
    _tool("debug_breakpoints", "列出当前断点。", {}),
    _tool("debug_clear",
          "清除断点。不传 id 则清除全部。",
          {"id": {"type": "integer"}}),
    _tool("debug_continue",
          "继续运行直到断点、异常、退出或超时。",
          {"timeout": {"type": "number"}}),
    _tool("debug_step",
          "源码级单步。mode: over / into / out。",
          {"mode": {"type": "string"},
           "count": {"type": "integer"}}),
    _tool("debug_interrupt",
          "打断正在运行的目标，回到提示符。",
          {}),
    _tool("debug_stack",
          "调用栈。可先切 thread / frame。",
          {"max_frames": {"type": "integer"},
           "thread": {"type": "integer"},
           "frame": {"type": "integer"}}),
    _tool("debug_threads",
          "线程列表与各线程首帧。",
          {"max_threads": {"type": "integer"}}),
    _tool("debug_locals",
          "当前帧局部变量与参数。",
          {"thread": {"type": "integer"},
           "frame": {"type": "integer"}}),
    _tool("debug_eval",
          "求一个表达式的标量值。复杂对象请用 debug_inspect。",
          {"expr": {"type": "string"}},
          ["expr"]),
    _tool("debug_inspect",
          "按 PDB / natvis / Qt 布局展开对象树。支持 depth、max_items、offset 分页。",
          {"expr": {"type": "string"},
           "depth": {"type": "integer"},
           "max_items": {"type": "integer"},
           "offset": {"type": "integer"}},
          ["expr"]),
    _tool("debug_memory",
          "读目标内存，返回十六进制转储。",
          {"address": {"type": "string"},
           "size": {"type": "integer"}},
          ["address"]),
    _tool("debug_modules",
          "模块与符号状态。PDB 缺失时 symbols_ok 为 false。",
          {"max_modules": {"type": "integer"}}),
    _tool("debug_raw",
          "窄逃生口：只允许查看类 cdb 命令。主路径不要用它。",
          {"command": {"type": "string"}},
          ["command"]),
]


def _call(name, args):
    args = args or {}
    if name == "debug_launch":
        return SESSION.launch(
            args["exe"], args=args.get("args"), sym=args.get("sym"),
            cdb=args.get("cdb"), timeout=args.get("timeout") or 60,
            source_path=args.get("source_path"),
            debug_heap=bool(args.get("debug_heap")),
            reload=args.get("reload"))
    if name == "debug_attach":
        return SESSION.attach(
            pid=args.get("pid"), name=args.get("name"),
            sym=args.get("sym"), cdb=args.get("cdb"),
            timeout=args.get("timeout") or 60,
            noninvasive=bool(args.get("noninvasive")))
    if name == "debug_open_dump":
        return SESSION.open_dump(
            args["path"], sym=args.get("sym"), cdb=args.get("cdb"),
            timeout=args.get("timeout") or 60,
            source_path=args.get("source_path"))
    if name == "debug_close":
        kill = True if args.get("kill") is None else bool(args.get("kill"))
        return SESSION.close(kill=kill)
    if name == "debug_status":
        return SESSION.status()
    if name == "debug_reload":
        return SESSION.reload(args.get("modules"))
    if name == "debug_break":
        return SESSION.set_breakpoint(
            location=args.get("location"), condition=args.get("condition"),
            data=args.get("data"), pass_count=args.get("pass_count"),
            reload=args.get("reload"))
    if name == "debug_breakpoints":
        return SESSION.list_breakpoints()
    if name == "debug_clear":
        return SESSION.clear_breakpoint(args.get("id"))
    if name == "debug_continue":
        return SESSION.cont(timeout=args.get("timeout"))
    if name == "debug_step":
        return SESSION.step(mode=args.get("mode") or "over",
                            count=args.get("count") or 1)
    if name == "debug_interrupt":
        return SESSION.interrupt()
    if name == "debug_stack":
        return SESSION.stack(max_frames=args.get("max_frames") or 12,
                             thread=args.get("thread"),
                             frame=args.get("frame"))
    if name == "debug_threads":
        return SESSION.threads(max_threads=args.get("max_threads") or 32)
    if name == "debug_locals":
        return SESSION.locals(thread=args.get("thread"),
                              frame=args.get("frame"))
    if name == "debug_eval":
        return SESSION.eval(args.get("expr"))
    if name == "debug_inspect":
        return SESSION.inspect(
            args.get("expr"), depth=args.get("depth") if args.get("depth") is not None else 3,
            max_items=args.get("max_items") or 24,
            offset=args.get("offset") or 0)
    if name == "debug_memory":
        return SESSION.memory(args.get("address"), size=args.get("size") or 64)
    if name == "debug_modules":
        return SESSION.modules(max_modules=args.get("max_modules") or 64)
    if name == "debug_raw":
        return SESSION.raw(args.get("command"))
    raise DebugError("unknown_tool", "未知工具：%s" % name)


def _result_text(payload, is_error=False):
    return {
        "content": [{"type": "text",
                     "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "isError": bool(is_error),
    }


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": mid,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "notifications/initialized" or method == "initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            payload = _call(name, args)
            is_error = not payload.get("ok", True)
            result = _result_text(payload, is_error=is_error)
        except DebugError as exc:
            result = _result_text(exc.as_dict(), is_error=True)
        except Exception as exc:
            _log(traceback.format_exc())
            result = _result_text(
                {"ok": False, "error": {"code": "internal",
                                        "message": str(exc)}},
                is_error=True)
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method in ("shutdown", "notifications/cancelled"):
        if method == "shutdown":
            try:
                SESSION.close(kill=True)
            except Exception:
                pass
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        return None
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": "Method not found: %s" % method}}


def _read_message(stdin):
    """同时接受 Content-Length 帧和 NDJSON。"""
    header = stdin.readline()
    if not header:
        return None
    if header.lower().startswith("content-length:"):
        length = int(header.split(":", 1)[1].strip())
        while True:
            line = stdin.readline()
            if line in ("\r\n", "\n", ""):
                break
        body = stdin.read(length)
        return json.loads(body)
    line = header.strip()
    if not line:
        return _read_message(stdin)
    return json.loads(line)


def _write_message(stdout, msg, framed):
    body = json.dumps(msg, ensure_ascii=False)
    if framed:
        data = body.encode("utf-8")
        stdout.write("Content-Length: %d\r\n\r\n" % len(data))
        stdout.flush()
        stdout.buffer.write(data)
        stdout.buffer.flush()
    else:
        stdout.write(body + "\n")
        stdout.flush()


def main():
    stdin = sys.stdin
    stdout = sys.stdout
    framed = False
    # 二进制读：先 peek 第一行判断帧格式
    try:
        first = stdin.buffer.readline()
    except Exception:
        first = b""
    if not first:
        return 0
    if first.lower().startswith(b"content-length:"):
        framed = True
        length = int(first.split(b":", 1)[1].strip())
        while True:
            line = stdin.buffer.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        body = stdin.buffer.read(length)
        pending = [json.loads(body.decode("utf-8"))]
    else:
        pending = [json.loads(first.decode("utf-8"))]

    while True:
        if pending:
            msg = pending.pop(0)
        else:
            try:
                if framed:
                    header = stdin.buffer.readline()
                    if not header:
                        break
                    if not header.lower().startswith(b"content-length:"):
                        continue
                    length = int(header.split(b":", 1)[1].strip())
                    while True:
                        line = stdin.buffer.readline()
                        if line in (b"\r\n", b"\n", b""):
                            break
                    body = stdin.buffer.read(length)
                    msg = json.loads(body.decode("utf-8"))
                else:
                    line = stdin.buffer.readline()
                    if not line:
                        break
                    text = line.decode("utf-8").strip()
                    if not text:
                        continue
                    msg = json.loads(text)
            except Exception as exc:
                _log("mcp read error: %s" % exc)
                break
        try:
            reply = handle(msg)
        except Exception:
            _log(traceback.format_exc())
            reply = None
            if msg.get("id") is not None:
                reply = {"jsonrpc": "2.0", "id": msg.get("id"),
                         "error": {"code": -32603, "message": "internal error"}}
        if reply is not None:
            if framed:
                data = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                stdout.buffer.write(
                    ("Content-Length: %d\r\n\r\n" % len(data)).encode("ascii"))
                stdout.buffer.write(data)
                stdout.buffer.flush()
            else:
                stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                stdout.flush()
    try:
        SESSION.close(kill=True)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
