---
name: msvc-cdb-debug
description: 用 cdb 调试 MSVC 构建的 Windows exe/dll，无需 Visual Studio。优先走 MCP 常驻会话：下断点、看栈和局部变量、按 PDB 展开复杂对象、分析崩溃 dump、处理卡死 hang、附加 PID。适用于任何带 PDB 的 MSVC 二进制。Use when debugging a Windows MSVC C++ EXE/DLL without Visual Studio, or when the user mentions cdb, WinDbg, PDB, crash dump, hang, attaching to a PID, or inspecting C++ containers.
---

# 用 cdb 调试 MSVC C++（不装 IDE）

先确认 MCP 工具是否可用（`debug_launch`、`debug_inspect` 等）。有 MCP 就走常驻会话，不要反复启动 CLI。没有 MCP 时，再用 `scripts/cdbg.py`。

命令表、容器读法、异常码见 [reference.md](reference.md)。MCP 注册方式见 [README.md](README.md)，路径用 `<skill根目录>`，不要写死本机用户目录。

## 你需要什么

- 带调试信息的 `.exe` / `.dll`（`/Zi` + `/DEBUG`），以及同一次构建的 `.pdb`。
- 或者一个正在运行的 PID，或一份 dump。
- Python 3.8+。
- 本 skill 自带 `cdb-x64/cdb.exe` 和 `cdb-x86/cdb.exe`，默认按目标架构自动选。

符号加载不上：MCP 传 `sym`；CLI 用 `--sym <PDB 目录>`。源码路径变过：`source_path` / `--source-path`。

## 先做哪一步

| 症状 | MCP | 无 MCP 时的 CLI |
|---|---|---|
| 崩溃 | `debug_launch` → `debug_continue` → `debug_stack` / `debug_locals` | `python scripts/cdbg.py crash app.exe` |
| 卡死 / 无响应 | `debug_attach` → `debug_threads` | `python scripts/cdbg.py hang <pid>` |
| 看某函数的变量 | `debug_launch` → `debug_break` → `debug_continue` → `debug_locals` | `python scripts/cdbg.py report app.exe --bp app!func --watch count` |
| 复杂对象 / 容器 | `debug_inspect` | `report --watch`；Qt 见 reference |
| 附加还在跑的进程 | `debug_attach` | `python scripts/cdbg.py attach <pid>` |
| 回看 dump | `debug_open_dump` | `python scripts/cdbg.py replay x.dmp` |

一次排查只开一个会话。查完用 `debug_close`。`attach` 看完传 `kill=false`，让目标继续跑。

## MCP 工作流

1. `debug_launch` / `debug_attach` / `debug_open_dump`
2. `debug_status`：确认停住、符号是否加载（`symbols_ok`）
3. `debug_break`：`location` 用 `app!func` 或 `file.cpp:12`；条件写 C++ 表达式，例如 `g_sink >= 6`
4. `debug_continue` 或 `debug_step`。GUI 要边跑边点界面时，用 `debug_continue wait=false`，操作完再 `debug_wait`
5. 先 `debug_snapshot` 看停在哪；再 `debug_inspect`。多个标量一次用 `debug_eval` 的 `exprs`
6. 换线程/帧：在 `debug_stack` / `debug_locals` 里传 `thread` / `frame`
7. `debug_close`

算法中间值当 print 探针用，不要改 C++：同一会话里 `debug_break` → `debug_continue` → `debug_eval` / `debug_inspect` 打印当前值，思考后再下新断点看下一个量。目标只启动一次。

`debug_inspect` 参数：`expr`、`depth`（默认 3）、`max_items`（默认 24）、`offset`（分页）。返回节点含 `kind`：`scalar` / `string` / `struct` / `container` / `pointer` / `cycle` / `opaque` / `error`。`truncated=true` 表示还有下层或更多元素；`inferred=true` 表示布局是推断的。

DLL 源码行断点：先 `debug_reload`，模块名带扩展名，例如 `demo.dll`。

## 必看的失败字段

- `symbols_ok=false` 或 `debug_modules` 里 `no symbols`：PDB 缺失或和 exe 不是同一版。先修符号，再看变量。
- `deferred=true`：行断点没解析。reload 对应模块后再下。
- `kind=error` / `eval_failed`：表达式不对，或当前帧没有这个符号。换帧，或先 `debug_locals`。
- 局部变量是 `0xcccccccc`：断在函数入口，参数还没落栈。改断在函数内某一行，或 `debug_step`。
- `optimized away` / `<unavailable>`：优化构建。换 Debug，或只看未优化的帧。
- `debug_continue` 超时后 `reason=interrupt`：这是打断，不是用户断点。工具会离开 `DbgBreakPoint` 注入线程，回到目标自己的线程再看栈和局部变量。

不要自己拼 cdb 条件断点。`debug_break` 的 `condition` 收 C++ 表达式。原始命令只在结构化工具不够时用 `debug_raw`。

## 架构

| 目标 | 调试器 |
|---|---|
| 64 位 exe / 进程 / dump | `cdb-x64` |
| 32 位 exe / 进程 / dump | `cdb-x86` |
| ARM64 | 直接报不支持 |

## 无 MCP 时的 CLI

所有调用走 `scripts/cdbg.py`。

```bat
python scripts/cdbg.py version
python scripts/cdbg.py crash app.exe
python scripts/cdbg.py report app.exe --bp app!func --watch "count" --format json
python scripts/cdbg.py hang <pid> --json
python scripts/cdbg.py session app.exe
```

`--cmd` 按给出顺序立刻执行。查看类命令必须放在 `--cmd g` **后面**。断点命中后再查看，用 `--on-hit`。

源码行断点必须先加载符号。条件断点写成 `.if (poi(app!counter)>=100) {} .else {gc}`，不要把条件塞进 `--bp`。

`run` / `session` / `probe` / `crash` / `report` / `step` 会自动 `.reload /f <exe>`。DLL 再加 `--reload demo.dll`。

批量 `run` 每次重启目标。边跑边加探针用 `session`；一次采多组值用 `probe`。

## 限制

- 一次一个进程。
- MinGW / clang 的 DWARF 用 gdb / lldb。
- ARM64 不支持。
- `attach` 受保护进程需要管理员权限。
- `!cs` / `!analyze` / `!heap` 需要系统符号，离线会挂起，见 [reference.md](reference.md)。
- 没有 PDB 时只能看地址和导出符号，不能可靠展开业务对象。
