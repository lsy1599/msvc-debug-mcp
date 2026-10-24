---
name: msvc-cdb-debug
description: 用 cdb 调试 MSVC 构建的 Windows exe/dll，无需 Visual Studio：下断点、看局部变量与容器、走调用栈、分析崩溃、附加运行中的进程。适用于任何带 PDB 的 MSVC 二进制，不依赖构建系统或工程配置。Use when debugging a Windows MSVC C++ EXE/DLL without Visual Studio — breakpoints, locals, containers, call stacks, crash triage, attach.
---

# 用 cdb 调试 MSVC C++（不装 IDE）

`cdb` 是 Windows SDK / WinDbg 附带的命令行调试器。Visual Studio 只是外壳；下面的一切都在终端里完成。

## 你需要什么

- 带调试信息的 `.exe` 或 dll（`/Zi` + `/DEBUG`），以及同一次构建产出的 `.pdb`，通常并排放。cdb 通过二进制里记录的路径找 PDB。
- 或者一个正在运行的 PID。
- 不需要工程配置、不需要构建系统知识、不生成临时文件。
- **本 skill 自带它描述的那两个调试器**：`cdb-x64\cdb.exe`（10.0.29661.1004）和 `cdb-x86\cdb.exe`（10.0.17763.132），默认按目标架构自动选（见「编译器、架构和 PDB 兼容性」）。`python scripts\cdbg.py version` 会把两份都列出来；实际用哪个看报告的 `"debugger"` 字段。Windows Kits 或 PATH 上的 cdb 只是兜底——老版本在源码行断点上的行为不一样（见下文）。同目录还有 `symchk.exe`（验证 exe 与 PDB 是否同一版，用法见「转储与现场捕获」）。

符号加载不上：给符号路径加 `--sym <PDB 目录>`；源码路径变过用 `.srcpath+ <源码根>`。

## 编译器、架构和 PDB 兼容性

### 调试器怎么选（默认自动）

| 目标 | 用哪个调试器 | 依据 |
|---|---|---|
| 64 位 exe / 进程 / dump | `cdb-x64` | PE `Machine=0x8664`；minidump `arch=9` |
| 32 位 exe / 进程 / dump | `cdb-x86` | PE `Machine=0x14C`；minidump `arch=0` |
| 显式 `--cdb` | 你指定的那个 | 架构错配直接报错，不会静默跑错 |

- exe 读 PE 头；`attach` / `hang` / `dump --pid` 查进程映像路径；`report --dump` / `replay` 读 minidump 的 `SystemInfo.ProcessorArchitecture`。
- `report --format json` 里有 `"debugger"` 字段，可以确认这次实际用了哪个 cdb。
- 找不到 `cdb-x86` 时会退回 x64 cdb 的 WOW64 模式并提示；显式 `--cdb` 优先，但 32 位调试器碰 64 位目标会报错（退出码 2）。

### 为什么 32 位目标要用 32 位 cdb

x64 cdb 能调 32 位目标（WOW64），但有四个实打实的代价（本机实测）：

| 现象 | x64 cdb（WOW64 模式） | cdb-x86 |
|---|---|---|
| `--ba` 数据断点 | 停在 `wow64cpu`，看不到写点 | 准确停在写它的源码行 |
| 抓出来的 dump 架构标签 | 标成 **AMD64**（`arch=9`） | 标成 **x86**（`arch=0`） |
| 模块视图 | 混入 64 位模块（同场景 10 个） | 只有 32 位模块（4 个） |
| 第一次 `g` | 先撞 `WOW64 breakpoint 0x4000001f` | 没有这个断点 |

所以默认按目标架构选。只有在显式 `--cdb <cdb-x64>` 时才会进 WOW64 模式，那时工具会自动 `sxd 4000001f` 并提示上面这些限制。

回归套件里对应两组测试，可直接复现：

```bat
python tests\run_tests.py --filter x86
python tests\run_tests.py --filter dump_arch
```

### 版本差异（要知情）

| | 版本 | 说明 |
|---|---|---|
| `cdb-x64` | 10.0.29661.1004 | 来自 WinDbg 商店包；natvis 15 个 |
| `cdb-x86` | 10.0.17763.132 | Windows SDK 自带；natvis 11 个，引擎较旧 |

- 两者都读 PDB 7.0：本机用 v141 / v142 / v143 编的 32 位目标，符号、源码行、数据断点都验过。
- 旧引擎少一些新 natvis 和扩展。要更新就装新版 Windows SDK 的 Debugging Tools，把 `cdb-x86` 目录整个换掉，工具会自动用新的。
- ARM64 目标没有对应调试器，会明确报不支持。

### 编译器矩阵

同一份源码换工具集编译，调试体验一样（PDB 7.0）：

| 编译器 | 工具集 | 结果 | 说明 |
|---|---|---|---|
| VS2017 | 14.16 (v141) | ✅ | 符号、局部、源码行、崩溃栈、行断点全通 |
| VS2019 | 14.29 (v142) | ✅ | 同上；Qt 5.15.2 `msvc2019` 的 PDB 也能直接读 |
| VS2022 | 14.37 (v143) | ✅ | 同上（本机默认） |
| VS2026 | 14.5x | ⚠ 未实测 | 本机没装。PDB 格式没变，但引擎比它旧；若符号加载失败，用 `--cdb` 指到 VS2026/新 SDK 自带的 `cdb.exe` |

`toolset_matrix` 会自动编译**本机装了的每一代工具集**并检查行号：

```bat
python tests\run_tests.py --filter toolset
```

### 其他已验证的边界

- **PDB 变体**：`/Zi`、`/Z7`（调试信息先留在 obj）、`/DEBUG:FASTLINK` 都能读；FASTLINK 的 PDB 换机器后如果中间文件缺失会退化，这是链接器的限制。
- **换机器**：PDB 里记的是编译机的源码绝对路径；源码搬家后栈上仍有函数名，但源码行和 `--source` 找不到，用 `.srcpath+ <新根>` 或 `--source-path`。
- **只给 exe 不给 PDB**：能跑、能看导出符号，但没有行号和局部变量（`symbols --symchk` 可确认）。
- **dump 的架构标签**：谁抓的 dump 就带谁的架构标签；`report --dump` 按标签自动选调试器。x64 cdb 抓的 32 位 dump 标成 AMD64，所以仍需 `--cdb cdb-x64` 回放（工具会自动选）。

## 命令怎么发

所有对 cdb 的调用都走 `scripts\cdbg.py`（参数以 argv 列表交给 cdb，不经过 shell，也不生成临时文件）：

```bat
python scripts\cdbg.py run app.exe --bp app!main --cmd g --cmd "dv /t /v" --cmd kn
```

注意顺序：`--cmd` 里 `bp` 之后的命令会**立刻**执行，所以查看类命令要放在 `--cmd g` 后面，否则程序还没跑就去看变量了。断点命中后再查看，用 `--on-hit` 更稳妥：

```bat
python scripts\cdbg.py run app.exe --bp app!LoadConfig --on-hit "?? cfg.count; gc" --cmd g
```

- `q` 杀掉目标；`qd` 分离、让目标继续跑。
- 想跑自己写好的 `.cdb` 脚本：`run app.exe --script 脚本.cdb`（本 skill 从不替你生成脚本）。脚本和 `--bp/--cmd/--on-hit` 互斥，同时给会直接报错——脚本会覆盖命令列表。
- 下文表格里的 `bp` / `dv` / `kn` 之类是 **cdb 内部命令**，作为 `--cmd` / `--on-hit` 的内容传进去，不用你自己去调 cdb 进程。
- 一次运行要在多处停下：把多个 `--bp` / `--cmd` 排好序，或用 `probe` 的 JSON 任务。

## 长链路：交互式优先

程序跑得久、要看的点又多时，别用一次性 `-c` 反复重跑——每加一个探针就重来一遍，代价全在程序运行时间上（cdb 自己启动只要 0.2–0.3 s）。

| 模式 | 适合 | 怎么用 |
|---|---|---|
| 批量 | CI、一次性取证 | `python scripts/cdbg.py run app.exe --bp app!main --cmd "dv /t /v" --cmd g` |
| 交互 | 链路长、边看边加断点 | `python scripts/cdbg.py session app.exe`，停住后直接敲命令 |
| 采集 | 一次启动要取很多值 | `python scripts/cdbg.py probe probes.json` |
| 附加 | 常驻进程 / GUI | `python scripts\cdbg.py attach <pid>`；按名字用 `attach --name app.exe`（看完自动 `qd` 分离） |

会话里 `bp` / `bc` / `??` / `dv` / `g` 都是现场加的，程序不重启：

```
(cdb)> bp app!LoadConfig
(cdb)> g
(cdb)> ?? cfg.count
(cdb)> bp app!Render "?? pageIndex; gc"
(cdb)> bc 1
```

能做到这一点，是因为 `-c` 里那批命令执行完、停在断点后，cdb 会继续从 stdin 读命令（实测：停住后追加 `kn 2` 正常打印栈）。`session` 就是把这层做成常驻管道。

想把"多位置、多变量"压缩成一次启动，用 `probe` + JSON（见文末「probe 任务文件」），不要为每个变量重启一次程序。

会话里 `g` 卡住（死循环、死锁）时，加 `--interrupt-on-timeout`：超时后自动 `DebugBreakProcess` 打开目标，回到提示符还能继续看栈。

```bat
python scripts\cdbg.py session app.exe --interrupt-on-timeout --timeout 5
(cdb)> g                      :: 5 秒后自动打断，提示 "… (已中断)"
(cdb)> kn 20
```

注意：目标程序若在读 stdin，会和调试器的命令流抢同一个管道（cdb 的固有限制），表现为命令超时；改用 `run`/`probe`，或先把输入喂完。`--app` 传以 `-` 开头的参数要写成 `--app=-x`。

长会话要留痕就加 `-logo dbg.log`（`-loga` 追加），别指望滚屏。

只有这几种情况才值得重跑：改了启动参数或环境变量、竞态现场变了、CI 无人值守。

## 命令

下表是**cdb 内部命令**（不是 shell 命令）：全部作为 `--cmd` / `--on-hit` 的内容传给 `scripts\cdbg.py`，或在 `session` 里直接敲。下表不再重复工具前缀。

| 动作 | 命令 |
|---|---|
| 断点：函数 / 源码行 / 条件 | `bp app!func` / `` bp `file.cpp:12` `` / `bp app!func ".if (poi(x)>=5) {} .else {gc}"` |
| 一次性断点 | `bp /1 app!func`（命中一次自动删除） |
| 重载函数 | `bm app!Class::Method`（`bp` 会报 Ambiguous symbol） |
| 模块还没加载 | `bu app!func`，或 `sxe ld:app.dll; g` 之后再 `bp` |
| 断点管理 | `bl`（列出断点与状态）/ `bc 2` 删 / `bd 2` 停用 / `be 2` 启用 |
| 数据断点：读 / 写 / 执行 | `ba r1 @addr` / `ba w4 @addr` / `ba e1 @addr`（数字是宽度，字节） |
| 谁改了这个值 | `r $t9=@@(&var); ba w8 @$t9+0x30; g; kn` |
| 统计某函数被调了多少次 | `r $t0=0` + `bp app!func "r $t0=@$t0+1; gc"`，之后 `? @$t0` |
| 运行 / 单步 | `g` / `p`（跳过）/ `t`（进入）/ `gu`（跳出） |
| 异常配置 | `sx` 列出全部；`sxe av` 第一次机会就断；`sxd av` 恢复默认；`sxn` 静默；`sxi av` 忽略 |
| 异常后放行 | `gn`（当未处理继续）/ `gh`（当已处理） |
| 局部变量（带类型和值） | `dv /t /v` |
| 展开结构体 / 容器 | `dx var`、`dx -r2 var` |
| 类型布局与偏移 | `dt module!Type @@(&var)` |
| C++ 表达式 | `?? result`、`?? a+b`（不能调用成员函数） |
| 格式化打印 | `.printf "n=%d\n", @@(n)` |
| 读字符串 / 内存 | `da 0x地址` / `du`（宽字符）/ `db` / `dd` / `dq` |
| 搜内存 | `s -a <起始地址> L?<长度> "text"`（ASCII）、`s -w`（宽字符）；`L?0` 是零长度，会什么都不搜 |
| 调用栈 | `kn`（`.frame 2` 切帧）/ `kb` / `kv` / `kp` |
| 线程：列表 / 栈 / 切换 / 冻结 | `~` / `~*k` / `~3s` / `~*f` 冻结、`~*u` 解冻 |
| 看源码 | `lsf <绝对路径>\file.cpp; ls 25,8` |
| 最后一次异常 | `.exr -1`；dump 里用 `.ecxr` 切到异常上下文 |
| 崩溃分析 | `!analyze -v`（慢，见「扩展命令与系统符号」） |
| 存 dump / 回看 | `python scripts\cdbg.py dump --pid <pid> --out x.dmp` / `python scripts\cdbg.py replay x.dmp`（`--json` 出结构化异常+栈） |
| 模块 / 符号 | `lm`、`x module!pattern` |
| 符号状态与排障 | `lm`（看 `deferred` / `private pdb symbols`）、`.reload /f <模块>`、`!sym noisy`、`.sympath` |
| 退出 | `q`（杀）/ `qd`（分离） |

给断点挂命令串（`bp app!func "…; gc"`）时，**内层双引号**在 PowerShell 5.1 / cmd 里要写成 `\"`，否则会被 shell 吞掉，cdb 只收到半条命令。

### 源码行断点必须先加载符号

`` bp `file.cpp:12` `` 只能对**符号已经加载**的模块解析。自带的 x64 cdb（10.0.29661）在符号未加载时把断点记成 deferred，然后**再也不重试**：`g` 会把程序跑完，断点一次都不命中。自带 x86 cdb（10.0.17763）是 2018 年的引擎，会自己重解 deferred——同一个写法在 32 位目标上可能"碰巧正常"，更容易误判。唯一的线索是启动横幅里那行 `could not be resolved, adding deferred bp`；`run`/`report`/`step` 都会检测这行并提醒你加 `--reload`。

在同一个 `-c` 里先强制加载，再下断点：

```
.reload /f app.exe; bp `C:\src\app\file.cpp:12`; g
```

- 模块名**必须带扩展名**：`.reload /f app` 静默无效。用 `x app!<任意符号>` 引一下也会触发加载。
- 符号断点 `bp app!func` 不受影响——查符号这个动作本身就会加载 PDB。

### 条件断点怎么写字

`bp` 后面引号里的东西**不是条件，是命中后执行的命令**。所以条件要写成"不满足就继续跑"：

```
bp app!work ".if (poi(app!counter) >= 100) {} .else {gc}"
```

- `.if (cond) {} .else {gc}`：条件成立就停下，不成立自动继续。
- **表达式里符号是地址**（MASM 规则），取值要 `poi()`：`poi(app!counter)`、`poi(ptr) + 8`。
  写裸 `counter >= 100` 比较的是地址，几乎永远成立，看起来像"条件没生效"。
- 走封装时用 `--on-hit` 传这段命令，别塞进 `--bp`：

```bat
python scripts\cdbg.py run app.exe --bp app!work --on-hit ".if (poi(app!counter)>=100) {} .else {gc}" --cmd g
```

实测：`--bp probe!bump --on-hit ".if (poi(g_sink)>=6) {} .else {gc}"` 会一直跑到 `g_sink==6` 才停。

### 进 DLL 里调试

进程加载的所有模块都能下断点、单步，DLL 和 EXE 没有区别。差别只在**符号什么时候就位**：

| 场景 | 做法 |
|---|---|
| 符号断点（`bp demo!Func` / `bp demo.dll!Func`） | DLL 还没加载也能下，加载后自动生效，不用处理 |
| **DLL 源码行断点** | 必须先 `.reload /f demo.dll`，否则 deferred 永不命中（就是上面那节说的坑）。工具里写 `--reload demo.dll` |
| 从 EXE 步入 DLL | `t` 直接进；`step --mode into` 同理 |
| DLL 没有 PDB | 栈里显示 `demo!NearestExport+0x…`，那是缺符号，不是进不去；配上 PDB 再看 |

实测（`DocumentOpenTest.exe` → `Framework.dll`）：

```
python scripts\cdbg.py run  <exe> --reload Framework.dll --bp "`...\DocumentManager.cpp:100`" --cmd g
python scripts\cdbg.py step <exe> --reload Framework.dll --bp Framework!DocumentManager::openFile --steps 6 --mode over
```

单步结果（位置列已经跨到 DLL 的源码）：

```
  0  DocumentManager.cpp:98   openFile          —
  1  DocumentManager.cpp:99   openFile+0x12     this=0x…  url=0x…
  2  DocumentManager.cpp:100  openFile+0x2c     type=0x…
```

`--reload` 可重复，`run` / `step` / `crash` / `report` 都支持。
- `scripts/cdbg.py` 在 exe 模式会自动加上 `.reload /f <exe>`；用 `-p` 附加时模块名未知，需要你自己先来一次。

## 符号没加载 / PDB 对不上

变量看不到、断点位置飘、栈里全是 `??`——九成是符号问题。先看模块状态：

```
lm                      # 每行末尾就是它的符号状态
.reload /f app.exe      # 强制加载，再 lm 复查
!sym noisy              # 还不行：让它打印到底去哪些路径找过 PDB
```

`lm` 末尾的三种状态：

| 状态 | 含义 | 怎么办 |
|---|---|---|
| `(deferred)` | 符号还没加载 | `.reload /f <模块>`（模块名带扩展名），或 `x <模块>!<任意符号>` |
| `(private pdb symbols) C:\...\x.pdb` | 正常 | 不用管 |
| `(no symbols)` / 找不到 | PDB 不在路径里，或与 exe 不是同一次构建（GUID/age 不匹配） | 把同一次构建的 PDB 放到 exe 旁边，或加 `-y <PDB 目录>` |

其它常见症状：

- 变量显示 `<unavailable>` 或 `value optimized away` → 优化构建把变量优化掉了，换 Debug，或给那个函数加 `/Od`。
- 行号和源码对不上 → 代码改了没重编，或源码路径变了：`.srcpath+ <源码根>` 后再 `lsf`。
- 栈里只有系统 DLL、没有你的函数 → 你的模块符号没加载，回到 `lm`。
- 缺 ntdll 等系统符号 → 见「扩展命令与系统符号」。

## 卡死 / 死循环 / 死锁

进程没崩，但不动了。先看**所有线程**，再看**谁在烧 CPU**。

**1. 看现场（不用重启进程）**

```
python scripts\cdbg.py attach <pid>
```
进去之后：

```
~*k            # 每个线程的栈
!runaway       # 每个线程的 CPU 时间：一直涨的那个就是死循环
```

`!runaway` 不需要系统符号，用户态直接可用。找到热的线程号后切过去：

```
~3s            # 切到 3 号线程
kb             # 带三个参数的栈
.frame 2       # 切到第 2 帧
dv /t /v       # 那一帧的局部变量
```

**2. 一条命令取证后放生**（进程继续跑，适合别人的机器或线上）

```
python scripts\cdbg.py hang <pid>
```

它内部就是 `~*k` + `!runaway` + `qd`；加 `--json` 直接拿到线程/栈的结构化结果。

**3. 死锁**

```
!cs -l             # 所有临界区 + 持有者
!critsec <地址>    # 单个临界区
```

这两条**依赖 ntdll 等系统 PDB**：缺符号会直接 `Bad symbols for NTDLL (error 3). Aborting.`，配了符号服务器但没缓存时会长时间没输出。见下一节。

**4. 死循环定位**

- 嫌疑函数上 `bp`，反复 `g`：每次都很快又停回同一个函数，它就在热路径上。
- 要精确计数：`r $t0=0`，然后 `bp app!func "r $t0=@$t0+1; gc"`，在后一个断点处 `? @$t0` 看总数。
- 断在循环出口前一行，`g` 迟迟不到就说明没退出。
- 想知道某个变量被谁改的：`ba w4 @addr`。

**5. 卡在等待，而不是死循环**

`~*k` 里看到 `NtWaitForSingleObject` / `NtDelayExecution` / `NtWaitForWorkViaWorkerFactory` 这类帧，说明它在等锁或等事件，不是空转。此时看 `!cs -l`，或者查这个 handle 的持有者。

## 竞态与线程冻结

多线程问题难复现，是因为"别的线程在动"。把不关心的线程冻住：

```
~*f            # 冻结所有线程
~3f            # 只冻结 3 号线程（~3u 解冻它）
~*u            # 全部解冻
? @$tid        # 当前线程号
```

只想在某个线程停下，用它做条件断点：

```
bp app!func ".if (@$tid != 0x1a2b) {gc}"
```

配合「卡死」那节的 `~*k` / `!runaway`：先看谁在动，再冻住不该动的，把竞态变成单线程问题。

## 扩展命令与系统符号

`!` 开头的命令来自扩展 DLL（`ext.dll` 等），能力与代价差别很大：

| 命令 | 依赖 | 用途 |
|---|---|---|
| `!runaway` | 无 | 每线程 CPU 时间，找死循环首选 |
| `!cs` / `!critsec` | ntdll 等系统 PDB | 临界区与持有者，查死锁 |
| `!heap` | 系统 PDB | 堆损坏、谁分配了这块内存 |
| `!analyze -v` | 系统 PDB + 时间 | 崩溃 dump 归纳，**不要对活进程随手用** |

要拿到系统符号，先给缓存目录，再给服务器地址：

```bat
set _NT_SYMBOL_PATH=srv*C:\symbols*https://msdl.microsoft.com/download/symbols
```

第一次会下载（几十 MB），之后走本地缓存。离线的机器就把 `C:\symbols` 整个拷过去。没缓存又没网时，只用 `!runaway` + `~*k` 这类不依赖系统符号的命令，别碰 `!cs` / `!analyze`——它们会卡住你几分钟。

## 表达式规则

- `??` 用 C++ 求值器：成员链、类型转换可用，**不能调用成员函数**。
- `?` 和 `r $tN = ...` 用 MASM 求值器；C++ 表达式要包进 `@@(...)`：`r $t0 = @@((char*)p + p->offset)`，然后 `du @$t0`。
- 引用参数在 `dv` 里显示成指针，用 `->` 而不是 `.`。
- 在函数第一条指令处，参数可能还没落栈（`0xcccccccc`）。断在函数内部某一行。
- 一个失败的 `??` 会吞掉 `-c` 里后面的命令。把有风险的表达式放最后，或拆成两次调用。

## 不用可视化器读值

1. `dx obj.member` —— 逐层展开原生成员；`dx obj` 只打印 `[Type: X]`。
2. `?? obj.member.chain` —— 标量与嵌套成员链，`?? &obj`。
3. `dt module!Type @@(&var)` —— 偏移表。对 struct 可靠，私有类成员可能看不到。
4. 手动读内存 —— 任何布局都能读：
   ```
   r $t0 = poi(@@(&obj))
   .for (r $t1=0; @$t1<3; r $t1=@$t1+1) { .printf "node %d:\n", @$t1; db @$t0 L18; r $t0 = poi(@$t0+0x10) }
   ```

没有 natvis 也能读容器，套路只有一条：对象地址 → 内部 begin / end 指针 → 元素个数 = `end - begin`，第 i 个元素地址 = 起始 + i × 元素大小。

```
?? (list.d->end - list.d->begin)   # 个数（字段名各容器不同）
dt <模块>!<元素类型>                # 元素布局：最后一项偏移 + 对齐 = 元素大小
```

- 元素起始通常在数据块头部之后，头部大小从 `dt` / `dx` 的字段偏移看出来。
- Qt 5 的 `QList` 就是这套：`d->begin` / `d->end` 给范围，元素区紧跟数据块头部。
- 字符串：ASCII 用 `da`，宽字符（`QString` / `wchar_t`）用 `du`。
- 容器在堆上时，先 `poi` 取 `d` 指针再按偏移读。

### STL 容器：`dx` 直接展开（自带 natvis）

自带的 `stl.natvis` / `gstl.natvis` 启动就加载，不用配置：

```
dx -r2 items        # vector<Item>：capacity + [0] [1]，每个元素的字段和值
dx -r3 graph        # map<string, vector<int>>：键 + 嵌套的 vector 元素
dx tags             # set<string>
dx trip             # tuple<int, string, double>
dx -r2 up           # unique_ptr：ptr 指向的对象
```

实测输出（`vector<Item>`，元素是带 string 的结构体）：

```
items : { size=0x2 } [Type: std::vector<Item,...>]
    [0] [Type: Item]
        id=1  name="alpha"  weight=1.500000
    [1] [Type: Item]
        id=2  name="beta"   weight=2.250000
```

`-r` 是展开层数：`-r1` 看直接成员，`-r2/-r3` 递归；层数越深输出越大，够用就停。

### Qt 容器：没有 natvis，用 `d->` 手读

Qt 不是 STL，本 skill 不带 Qt natvis，`dx list` 只给 `QListData` 原始布局。两条路够用：

```
?? entities.d->end - entities.d->begin          # 元素个数 → 2
?? entities.d->array[0]                         # 第 0 个元素（QList 存指针时就是元素本身）
dx -r1 *(GraphicsEntity*)entities.d->array[0]   # 转成具体类型后看字段
```

`QMap` / `QString` 同理：字段在 `d->` 里，字符串用 `du`（UTF-16 存储）或 `da`。

## 崩溃三步

```bat
python scripts\cdbg.py crash app.exe
```

`crash` 内部是 `g` → `.exr -1` → `kn` → `dv /t`：`g` 在未处理异常处停下，`.exr -1` 打印异常码和故障地址（例如读到 `0x28`，通常意味着空指针 + 字段偏移），`kn` 打印带源码行的栈，`dv /t` 打印崩溃帧的局部变量。如果程序正常退出，`g` 会直接跑完，后面几条只是空转。

想抓**第一次机会**异常（异常被 catch 掉、程序没崩但状态不对）：加 `--first-chance`（等价 `sxe av`），或 `--sxe eh` 抓 C++ 异常。

现场来不及接上时，先留证据：

```bat
python scripts\cdbg.py crash app.exe --dump C:\temp\crash.dmp
```

之后回看：`python scripts\cdbg.py replay C:\temp\crash.dmp --cmd .ecxr --cmd "kn 20"`。`.ecxr` 切到异常上下文再 `kn` / `dv`；`!analyze -v` 能给异常类型和可疑模块（慢，且要系统符号）。

## C++ 异常：谁 throw 的

访问违例 `g` 就会停，但 `throw` 出来的 C++ 异常默认可能被 catch 掉、程序继续跑。先看有哪些异常配置：

```
sx                  # 列出全部：av / eh / clr ...（含当前是第一次还是第二次机会断）
sxe eh              # C++ EH 异常改成一发生就断（默认只在第二次机会断）
sxe 0xE06D7363      # 按异常码抓 MSVC 的 throw 现场
```

停下后 `kn` 看是谁抛的，`dv` 看局部变量。Qt 里 `qFatal` / `Q_ASSERT` 走 `abort()`，表现为 `0xC0000409`，不是 C++ 异常。

异常码速查：

| 码 | 含义 | 常见来源 |
|---|---|---|
| `0xC0000005` | 访问违例 | 空指针 / 野指针（读到 `0x28` ≈ null + 字段偏移） |
| `0xC0000409` | 栈缓冲区溢出 / fastfail | `abort()`、Qt `qFatal`、`__fastfail` |
| `0xE06D7363` | MSVC C++ 异常 | `throw`，配 `sxe` 抓 |
| `0xC00000FD` | 栈溢出 | 无限递归 |
| `0xC0000135` | 缺 DLL | 依赖没部署 |
| `0x80000003` | 断点指令 | `int 3` / 调试器初始断点，正常现象 |

## 转储与现场捕获

调试器不在场时（程序在别人机器上崩了、卡死了，你不在旁边），靠 dump。

**正在调试时**

```
.dump /ma C:\temp\crash.dmp
```

（这条是 cdb 内部命令：在 `session` 里直接敲，或 `run --cmd ".dump /ma ..."`。）

**程序卡住，要留证据再放生**

```bat
python scripts\cdbg.py dump --pid <pid> --out C:\temp\hang.dmp
```

加 `--kind mini` 抓小 dump。目标进程不会被杀，dump 完自动分离。

**程序自己崩、接不上调试器** —— 用 Windows 自带的 LocalDumps，不属于 cdb 用法（要管理员权限，改完对全机生效）：

```
reg add "HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps" /v DumpFolder /t REG_EXPAND_SZ /d C:\dumps /f
reg add "HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps" /v DumpType /t REG_DWORD /d 2 /f
```

`DumpType`：`1` 迷你、`2` 完整。只想对某一个程序生效，就把这两个值放到 `...\LocalDumps\<程序名.exe>` 子键下。本 skill 不会替你改注册表，这段只是备选方案。

**体积取舍**：`/ma` 带全部内存（实测 90 MB 级起步）；`/m` 只留栈和少量内存，体积小，但要看的大对象可能不在里面。

**回看**

```bat
python scripts\cdbg.py replay C:\temp\crash.dmp --cmd .ecxr --cmd "kn 20"
```

`.ecxr` 切到异常上下文（dump 里不需要 `g`），再 `kn` / `dv`。

**验证 exe 和 pdb 是不是同一版**（自带的小工具，比猜 `lm` 状态快）：

```bat
python scripts\cdbg.py symbols app.exe --symchk
```

看到 `PDB Matched: TRUE`、`FAILED files = 0` 就是同一份构建；不匹配会直接报出来。

## 调试报告

`report` 把停下那一刻的现场收成一份 Markdown；`--out` 落盘时控制台只打摘要：

```bat
python scripts\cdbg.py report app.exe --bp app!Editor::onPaint --watch "count" --out report.md
python scripts\cdbg.py report --dump C:\temp\crash.dmp --out report.md
```

能打印什么（✅ = 默认进报告）：

| 类别 | 命令 | 默认 |
|---|---|---|
| 调用栈（带源码行） | `kn` | ✅ 12 帧 |
| 局部变量与参数（带类型） | `dv /t /v` | ✅ |
| Watch 表达式 | `??` / `dx` | ✅ 你给的 |
| 异常码与故障地址 | `.exr -1` | ✅ |
| 线程与各线程首帧 | `~*k` | ✅ 5 个 |
| 模块与符号状态 | `lm` | ✅ 10 个 |
| 寄存器 | `r` | `--full` |
| 全局变量 | `x` + `??` | 用 `--watch` 加 |
| 内存 / 类型布局 / 堆 / 句柄 | `db` `dt` `!heap` `!handle` | 不进报告 |

裁剪是为了省 token：帧 12、线程 5、模块 10、值 60 字符；`--full` 全给。栈深时标题写成 `调用栈 (12/44)`，末尾标 `… 省略 32 帧`；内联帧（`(Inline Function)`）会保留并标 `(inline)`，不会出现帧号断层。

输出格式 `--format`：`text`（终端对齐表格，无管道符）、`md`（Markdown 表格）、`json`；默认 `auto`——终端里用 `text`，重定向/`--out` 用 `md`。

```bat
python scripts\cdbg.py report app.exe --bp app!main --watch "count" --format text
```

**看调用者的变量**：`--frame N` 先 `.frame N` 再收集，`--thread N` 先切线程。查"谁把坏参数传进来的"就靠这个：

```bat
python scripts\cdbg.py report app.exe --bp app!work --frame 2   :: 看上一层的局部变量
python scripts\cdbg.py report app.exe --bp app!work --thread 3  :: 看第 3 个线程的栈
```

**数据断点**（谁改写了这块内存）：`--ba "w4 app!counter"`，`run` 和 `report` 都支持。初始断点处没有线程上下文，工具会自动先停在入口再设断点：

```bat
python scripts\cdbg.py run app.exe --ba "w4 app!g_sink" --cmd "kn 3"
python scripts\cdbg.py report app.exe --ba "w4 app!g_sink" --format text
```

**Watch 里的容器会自动展开**（靠 natvis），报告里直接看到成员值：

```
  customers = { size=0x2 }
     [0]
         id = 1
         name = "Alice"
         addr
             city = "Shanghai"
             zip = 200000
         scores = { size=0x3 }
             [0] = 90
             [1] = 85
             [2] = 77
         active = true
```

- 默认展开 3 层、最多 24 行；`--full` 放到 5 层 / 200 行；`std::string` 的逐字符元素会被过滤掉。
- Qt 容器没有 natvis，不会展开（值列显示 `—`）：用 `--watch "entities.d->end - entities.d->begin"` 看个数。

## 单步与 Watch

```bat
python scripts\cdbg.py step app.exe --bp app!Editor::onPaint --steps 10 --watch count
```

| VS | 这里 |
|---|---|
| F10 步过 | `--mode over`（`p`） |
| F11 步入 | `--mode into`（`t`） |
| Shift+F11 跳出 | `--mode out`（`gu`） |

每步一行，只列**这一步变了**的局部变量；Watch 另出一张"随步变化"表。交互式单步就直接用 `session`，进去敲 `p` / `t` / `gu`。

**先开源码单步**：cdb 默认按**指令**单步，`p` 一次只走一条机器指令，行号几乎不动。`step` 内部会自动发 `l+t` 切到源码级；手动在 `session` 里单步前先敲一次 `l+t`（`l+t` 后 `Source options are 1`，`p` 才会按行走）。

`step` 也认 `--format text|md|json`（默认 `auto`）；`text` 下位置列压成 `文件:行号  函数名`，一屏能看十几步。

## 附加进程与 GUI 程序

- `python scripts\cdbg.py attach <pid>` / `attach --name app.exe` 附加到运行中的进程，默认看完 `~*k` + `!runaway` 就 `qd` 分离，不杀它。
- GUI（`WIN32` 子系统）程序没有 stdout，调试器输出是唯一输出流。
- 服务或启动器用 `-o`，连带调试它创建的子进程。

## 边界测试与已知边界

自带回归套件，覆盖终端/GUI/崩溃/卡死/符号/路径/报告/架构选择/工具自身错误路径，共 88 项：

```bat
python tests\run_tests.py             :: 全跑
python tests\run_tests.py --filter crash
```

探针 `tests\probe.cpp` 按需编译；缺 MSVC、缺本仓库 exe 的项自动 SKIP（详见 `tests\README.md`）。

实测确认的边界：

| 边界 | 行为 |
|---|---|
| 栈极深 | 默认走 1000 帧统计总数，`--full` 走 2000；超出部分不显示 |
| 容器元素极多 | 展开默认 24 行，`--full` 200 行，其余标 `… 已截断` |
| 目标自己打印 `0:000>` | 不会骗到会话：提示符必须独占一行 |
| 缺 PDB | 栈只有地址、变量不可见；`symbols --symchk` 可确认 |
| 路径 > 260 字符 | Windows/cdb 的硬限制；工具直接报「路径过长」，用 `subst` 映射短盘符 |
| 父进程被杀 | cdb 和目标进程由 Job 对象托管，会一起回收，不留孤儿 |
| 条件断点写错形状 | cdb 不报错、静默变成普通断点；用 `.if (poi(x)>=N) {} .else {gc}`，符号要 `poi()` 取值 |
| 输出含多字节字符 | 按 UTF-8 增量解码，跨 4 KB 块的中文/emoji 不会变 `�` |
| 路径含中文或空格 | 可用，`dump` 的落盘路径同样可用 |
| 32 位目标 | 默认自动用 `cdb-x86`（数据断点、dump 架构标签都正确）；显式 `--cdb cdb-x64` 才进 WOW64 模式 |
| `--timeout` 到点 | kill 目标并返回 130，不留残留进程 |
| 会话里 `g` 卡死 | `--interrupt-on-timeout` 会 `DebugBreakProcess` 打开目标，回到提示符 |
| 目标读 stdin | 会和调试器抢命令流（cdb 固有限制）：提示改用 `run`/`probe`，不会静默挂死 |
| 以 `-` 开头的程序参数 | 写 `--app=-x` |
| 目标在提示符前退出 | 明确报「cdb 在启动阶段就退出」，不是 Python 栈 |
| exe 路径不存在 | 一条可读错误，返回 2 |

## 限制

- 一次一个进程。批量模式（`run`）每次都会重启目标；要边跑边加探针用 `session`，要一次取多组值用 `probe`。小应用启动约 0.2–0.3 s；对时序敏感的多线程问题请用 WinDbg GUI。
- MinGW / clang 的 DWARF 二进制 cdb 调不了，用 gdb / lldb。
- 老版本 cdb 显示 STL 容器很差。自带的两份都含 STL natvis（`cdb-x64\Visualizers` 15 个，`cdb-x86\Visualizers` 11 个，启动时自动加载）；要加自己的就 `.nvload <file>`。
- UTF-8 源码里的中文注释在 `ls` 里可能显示成 `?`；以 `kn` 给的行号为准，直接用编辑器读文件。
- 源码行断点的行为依赖符号状态（见上）。Kits 的 2018 版会自己重解 deferred 行断点，新版不会；一次排查固定用一个 cdb，两次结果才可比。
- `cdb` 以目标的退出码退出，所以 `q` 中途杀掉程序可能返回非 0，即使调试本身没出问题。
- 需要系统符号的扩展命令（`!cs`、`!analyze`、`!heap`）在离线环境会挂起或直接 abort，见「扩展命令与系统符号」。
- `attach` 到受保护进程需要管理员权限 / `SeDebugPrivilege`，否则报拒绝访问。
- `!wow64exts` 没验证：默认按架构选调试器，正常不会进 WOW64；只有显式 `--cdb cdb-x64` 调 32 位目标时才需要，真遇到先 `lm` 确认架构再查 WinDbg 文档。
- 堆损坏（PageHeap）要用 `gflags`（需管理员）加系统符号，本 skill 不含；`procdump` 属外部工具也没打包——上面三种抓 dump 的方式够覆盖。

## 工具 `scripts/cdbg.py`

无状态：没有配置文件、不探测工程、不写临时文件。所有参数都以 argv 列表交给 cdb，**从不拼 shell 字符串**——所以引号、反引号、分号都不用你操心。

| 子命令 | 用途 |
|---|---|
| `run <exe>` | 启动并执行命令（`--bp` / `--on-hit` / `--cmd`，可重复） |
| `session <exe>` | 持久会话：停住后继续敲命令，程序不重启（支持 `--record` / `--script`） |
| `probe <job.json>` | 一次启动，多个断点、多组值，输出 JSON |
| `crash <exe>` | 崩溃取证：`g` + `.exr -1` + `kn` + `dv`，`--dump` 顺带存转储，`--json` 出结构化结果 |
| `report <exe\|--dump>` | 调试报告：栈、Watch、局部变量、线程、模块 → Markdown/JSON |
| `step <exe> --bp …` | 单步跟踪：每步位置 + 变化了的变量 + Watch 历史 |
| `attach <pid>` | 附加（`--noninvasive` 可用） |
| `dump` | 抓 dump（`--pid` 或 exe） |
| `replay <dump>` | 打开 dump 回看 |
| `hang <pid> --json` | 卡死快照：线程 + 栈 |
| `symbols <exe> --symchk` | 符号体检 + PDB 匹配验证 |
| `version` | 打印 cdb 路径与版本 |
| `selftest --exe <样本>` | 内置自检：13 项逐条 PASS/FAIL |
| `cdb <原始参数>` | 逃生口：原样透传给 cdb |

```bat
python scripts\cdbg.py run   C:\proj\bin\app.exe --bp app!main --on-hit "dv /t /v; gc" --cmd g
python scripts\cdbg.py crash C:\proj\bin\app.exe --dump C:\temp\crash.dmp
python scripts\cdbg.py report C:\proj\bin\app.exe --bp app!main --watch "doc->_currentPage" --out report.md
python scripts\cdbg.py report C:\proj\bin\app.exe --bp app!main --source 3 --cmd "dd /c 4 &counter"
python scripts\cdbg.py hang  1234 --json
python scripts\cdbg.py selftest --exe C:\proj\bin\app.exe
python scripts\cdbg.py cdb -z C:\temp\crash.dmp -c "kn 20; q"
```

- `--on-hit` 里的命令串由脚本负责加引号：**不用写 `\"`**，这正是它取代手拼命令行的原因。
- 默认 cdb：按目标架构选 `cdb-x64\cdb.exe` 或 `cdb-x86\cdb.exe`，其次 Windows Kits / PATH；`--cdb` 或 `CDBG_CDB` 覆盖。
- 默认符号路径只有 exe 所在目录（不访问网络，离线不卡）；`--sym` 追加，`--sym-server URL` 显式开符号服务器。
- `report` 还能带现场：`--source N` 附当前行前后 N 行源码；`--cmd "dd …"` 收集前后跑任意命令并把输出写进报告；`--bp-pass N` 跳过前 N 次命中。
- DLL 的源码行断点要先 `--reload demo.dll`（详见「进 DLL 里调试」）。
- `run` 自动 `.reload /f <exe>`（源码行断点开箱可用），`--no-reload` 可关。
- 默认加 `-hd`（不用调试堆，见下一节）；`--debug-heap` 关掉，保留调试堆检测。
- 每个命令都有 `--timeout`，卡死自动终止，不会挂你半天。
- cdb 的其余开关也有对应参数：`--child`(-o)、`--eval`(-ee)、`--image-path`(-i)、`--source-path`(-srcpath)、`--break-on-start`(-bonc)、`--sxe`(前置 `sxe`)、`--verbose`(-v)、`--sym-verbose`(-n)、`--no-lines`；没建模的走 `cdb` 逃生口。
- 旧写法仍然可用：`python scripts\cdbg.py <exe> -- "bp ..." "g" "dv"`。
- 只有 `py` 没有 `python` 时用 `py -3 scripts\cdbg.py ...`；完全没有 Python 时才回退到 `cdb-x64\cdb.exe -c "..."`（语法同上，但引号要自己处理）。

### probe 任务文件

```json
{
  "exe": "C:/proj/bin/app.exe",
  "sym": ["C:/proj/bin"],
  "timeout_s": 60,
  "stops": [
    { "bp": "app!LoadConfig", "exprs": ["this", "@$tid"], "cmds": ["kn 3"], "hits": 1, "continue": false }
  ]
}
```

`stops` 里每一项都是一个断点：`exprs` 是表达式（工具自动套 `??`，裸 `g_sink` 也能用；以 `?`/`!`/`.` 开头的原样发），`cmds` 是原样命令（`kn 3`、`dt Foo` 这类），`hits` 收几次，`continue` 为 true 时收完继续跑。结果：

```json
{ "stops": [ { "bp": "app!LoadConfig", "hits": [ { "values": { "this": "...", "@$tid": "..." } } ] } ] }
```

## 调试堆：为什么一挂调试器就变慢

cdb 默认给**新启动**的进程启用 Windows 调试堆：每次分配前后加保护页、填充 `0xCD`、校验尾部。好处是越界/重复释放更容易当场暴露，代价是分配变慢。

实测（Qt 程序从启动到主窗口显示完成）：

| 模式 | 耗时 |
|---|---|
| 不带调试器 | 0.6–0.8 s |
| cdb + `-hd`（默认） | **2.2 s** |
| cdb 默认（开调试堆） | 7.7 s |

差了 3.5 倍，很容易被误判成"程序启动很慢"。所以 `scripts/cdbg.py` 默认加 `-hd`；查堆越界、重复释放这类内存问题时再加 `--debug-heap` 把检测打开。

`-hd` 只影响**启动**的进程；`attach` 的进程堆早已建好，不受影响。等价环境变量是 `_NO_DEBUG_HEAP=1`，两者选一个即可。
