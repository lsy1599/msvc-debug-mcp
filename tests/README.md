# 边界测试

一组可重复的回归测试，覆盖终端程序、GUI 程序、崩溃、卡死、符号、路径、报告格式和工具自身的错误路径。

## 跑

```bat
python tests\run_tests.py            :: 全跑
python tests\run_tests.py --filter crash
python tests\run_tests.py --no-build :: 复用上次编译的 probe.exe
```

输出：`PASS` / `FAIL` / `SKIP`，末尾汇总。有 FAIL 时退出码 1。

## 依赖

| 依赖 | 用途 | 缺失时 |
|---|---|---|
| MSVC（VS 2017+ / v141 及以上，带 x64 工具链） | 编译 `probe.cpp` | 相关项 `SKIP` |
| `CDBG_DESIGNER_BIN` 指向的 `LabelDesigner.exe`（也可用 `CDBG_DESIGNER_ROOT`） | GUI 场景 | `gui_*` 项 `SKIP` |
| `DocumentOpenTest.exe` + `Framework.dll` 源码 | DLL 里的源码行断点 | `dll_line_bp` 项 `SKIP` |

探针第一次跑会编译到 `tests/build/`，之后复用。

## 测什么

| 组 | 项 | 覆盖 |
|---|---|---|
| A 终端 | 17 | 正常退出、坏路径、5 种崩溃、死循环超时、死锁、多线程、深栈、大容器、unicode、伪造提示符、大量输出、`--` 传参 |
| B GUI | 2 | 启动断点、attach 后不杀进程 |
| C 符号/路径 | 6 | DLL 源码行断点、缺 PDB、中文+空格目录、坏 `--out`、dump 不存在、32 位目标 |
| D 报告/单步 | 4 | 三种格式、断点不命中、单步到退出、坏 watch |
| E 工具自身 | 6 | 帮助、旧写法、并发、selftest、cdb 逃生口、文档一致性 |
| F 新能力 | 15 | 选帧/选线程、数据断点、超时打断、stdin 冲突、按名附加、JSON、dump 回放、`gu` |
| G 底层 | 3 | 回显裁剪、跨块 UTF-8、deferred 断点提示 |
| H 高级语义 | 15 | 条件断点、on-hit、脚本、非侵入附加、mini dump、`--full`、C++ 异常、symchk |
| I 覆盖 | 2 | 参数冒烟（10 个变体）、参数覆盖检查 |
| J 可靠性 | 3 | 孤儿进程回收、解析器模糊输入、性能门禁 |
| K 新功能 | 5 | probe 表达式糖、源码上下文、断点跳次数、报告附加命令、符号服务器 |
| L 边界 | 3 | 超长路径、特殊字符目录、`--break-on-start` |
| M 工具链 | 3 | MSVC 工具集矩阵、`--cdb` 位置、x86 数据断点 |
| N 架构 | 4 | 架构错配、dump 架构标签、dump 自动选调试器、报告 debugger 字段 |
| O 行为缺口 | 7 | ARM64 拒绝、session/probe 源码行断点、按名附加 x86、probe 显式 `--cdb`、`hits` 采集、probe `--timeout` |
| P MCP/结构 | 10 | dx 解析、会话 inspect 嵌套 STL/map、链表环与树、条件断点、MCP 会话、stdio 握手、MCP 探针回路、异步 continue 与 snapshot、超时打断后回到业务线程、MCP 打开 dump |

`probe.cpp` 的模式：`exit sleep stdin spam spam-unicode prompt unicode args crash-av crash-throw crash-abort crash-stack crash-fpe loop deadlock threads deep <n> write-g big <n> structs`。

## 加一项测试

在 `run_tests.py` 里写 `def t_xxx(): ...`，用 `check(条件, 说明)` 断言，抛 `Skip("原因")` 表示跳过，然后把函数加进 `TESTS`。
