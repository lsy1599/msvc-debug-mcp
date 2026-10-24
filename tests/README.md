# 边界测试

一组可重复的回归测试，覆盖终端程序、GUI 程序、崩溃、卡死、符号、路径、报告格式和工具自身的错误路径。

## 跑

```bat
python tests\run_tests.py            :: 全跑，88 项
python tests\run_tests.py --filter crash
python tests\run_tests.py --no-build :: 复用上次编译的 probe.exe
```

输出：`PASS` / `FAIL` / `SKIP`，末尾汇总。有 FAIL 时退出码 1。

## 依赖

| 依赖 | 用途 | 缺失时 |
|---|---|---|
| MSVC（任意 VS 2019+，带 x64 工具链） | 编译 `probe.cpp` | 相关项 `SKIP` |
| `C:\workspace\cpp\Designer\build\bin\DEBUG\LabelDesigner.exe` | GUI 场景 | `gui_*` 项 `SKIP` |
| `DocumentOpenTest.exe` + `Framework.dll` 源码 | DLL 里的源码行断点 | `dll_line_bp` 项 `SKIP` |

探针第一次跑会编译到 `tests/build/`，之后复用。

## 测什么

| 组 | 项 | 覆盖 |
|---|---|---|
| A 终端 | 17 | 正常退出、坏路径、5 种崩溃（AV/throw/abort/栈溢出/除零）、死循环超时、死锁 `hang --json`、多线程、300 层深栈、5 万元素容器、含 `error` 字样的值、目标伪造提示符、10 万行输出、`--` 传参 |
| B GUI | 2 | 启动断点、attach 后 `qd` 不杀进程、`hang` 拿栈 |
| C 符号/路径 | 6 | DLL 源码行断点、缺 PDB、中文+空格目录、`--out` 目录不存在、dump 不存在、32 位目标 |
| D 报告/单步 | 4 | 三种格式、断点不命中、单步到目标退出、坏 watch 表达式 |
| E 工具自身 | 6 | 帮助/无参数、旧写法、并发、selftest、cdb 逃生口、**文档一致性**（SKILL.md 里的命令/参数必须真的存在） |
| F 新能力 | 15 | 选帧/选线程、数据断点、超时打断、stdin 冲突提示、按名附加、`crash --json`、`hang` CPU、watch 注入、负数参数、dump 回放、`gu` |
| G 底层 | 3 | 回显裁剪不误删、跨块 UTF-8 解码、deferred 断点提示 |
| H 高级语义 | 17 | 条件断点、on-hit 配对、脚本模式/互斥、非侵入附加、mini dump、dump 报告、裁剪上限、`--full` 寄存器、C++ 首轮异常、模块加载断点、log/record、`replay --json`、hang 状态、symchk |
| I 覆盖 | 2 | 参数冒烟（18 个参数）、**参数覆盖检查**（新增参数不写测试会红） |
| J 可靠性 | 3 | 孤儿进程回收、解析器模糊输入（1500 例）、性能门禁（run<5s / report<8s） |
| K 新功能 | 5 | probe 表达式糖、源码上下文、断点跳次数、报告内附加命令、符号服务器环境 |
| L 边界 | 3 | 超长路径干净报错、特殊字符目录、`--break-on-start` |
| M 工具链 | 3 | 本机每一代 MSVC 工具集（v141/v142/v143…）、`--cdb` 前后位置、x86 数据断点 |
| N 架构 | 4 | 架构错配报错、dump 架构标签、dump 自动选调试器（含耗时门禁）、报告 debugger 字段 |

`probe.cpp` 的模式：`exit sleep stdin spam prompt unicode args crash-av crash-throw crash-abort crash-stack crash-fpe loop deadlock threads deep <n> big <n>`。

## 加一项测试

在 `run_tests.py` 里写 `def t_xxx(): ...`，用 `check(条件, 说明)` 断言，抛 `Skip("原因")` 表示跳过，然后把函数加进 `TESTS`。
