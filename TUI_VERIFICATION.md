# TUI 语法实测清单 (SPEC R6)

R6 的要求是：**命令语法必须在目标版本实测通过后才准进 journal，禁止凭记忆写完不验。**
这份清单记录每条命令的实测状态，以及在结果机上还要补验什么。

## 实测环境

| 项 | 值 |
|---|---|
| 实测用 Fluent | **2024 R2, build 10192** (`C:\Program Files\ANSYS\2024R2\v242\fluent\ntbin\win64\fluent.exe`) |
| 实测用算例 | `110_beifen\...\FFF-1.2-1-00000.cas.gz` + 同名 `.dat.gz`（真实 110 kV 算例，不是构造的） |
| 算例写出版本 | `fluent20.2.0 build-id: 10176`（即 2020 R2） |
| 调用方式 | `type <journal> \| fluent 3ddp -g -t4 -wait`（stdin 喂入，提示符会回显到日志） |
| 目标机版本 | **2020 R2** |

### 为什么没在 2020 R2 上实测

本机装了 2020 R2（`C:\Program Files\ANSYS Inc\v202\...`），但**取不到 license**：

```
ANSYS LICENSE MANAGER ERROR: Could not connect to any license server.
    ANSYSLI_SERVERS: 2325@localhost
    FLEXlm Servers:  1055@localhost
```

实测：`1055` 在监听（FlexNet 服务在跑），`2325`（ANSYS Licensing Interconnect）**没有监听**，
服务列表里也没有对应的 Interconnect 服务。2024 R2 用同一个 `1055@localhost` 却能正常取到
license，所以是 2020 R2 这条链路的 Interconnect 缺失，不是许可证本身的问题。

因此本清单里的命令是在 2024 R2 上跑通的。2020 R2 与 2024 R2 在这几条报告类命令上历史上是
一致的，但**这不是实测**，所以下面 §3 列了到结果机后必须做的确认动作。

---

## 1. 已实测通过的命令（2024 R2，真实算例，逐条跑过并产出了正确数值）

每条都在会话里用 `(display "###MARK-xxx###")` 做了哨兵，确认没有发生提示符错位。

| # | 命令形式 | 结果 |
|---|---|---|
| 1 | `/file/set-batch-options no no no` | OK。三个参数依次是 confirm-overwrite? / exit-on-error? / hide-questions? |
| 2 | `/file/read-case "<正斜杠路径>"` | OK |
| 3 | `/file/read-data "<正斜杠路径>"` | OK |
| 4 | `/mesh/check` | OK，输出 `Domain Extents` |
| 5 | `/define/boundary-conditions/list-zones` | OK，输出 id/name/type/material/kind 表 |
| 6 | `/surface/iso-surface x-coordinate <name> () <zone> () <value> ()` | OK，见下方陷阱① |
| 7 | `/report/surface-integrals/area <surf> () yes "<file>"` | OK → `0.0025262549 m²` |
| 8 | `/report/surface-integrals/area-weighted-avg <surf> () x-velocity yes "<file>"` | OK |
| 9 | `/report/surface-integrals/area-weighted-avg <surf> () pressure yes "<file>"` | OK，表头写 `Static Pressure` |
| 10 | `/report/surface-integrals/mass-flow-rate <surf> () yes "<file>"` | OK |
| 11 | `/report/volume-integrals/volume <zone> () yes "<file>"` | OK → `fluid_dy 0.027423753`, `fluid_gy 0.049324891` |
| 12 | `/report/volume-integrals/maximum <zone> () velocity-magnitude yes "<file>"` | OK |
| 13 | `/report/volume-integrals/maximum\|minimum <zone> () x-coordinate yes "<file>"` | OK，用来定 SIGN_CONVENTION |
| 14 | `/report/fluxes/mass-flow yes yes "<file>"` | OK，第一个 yes = 全部边界，第二个 yes = 写文件 |
| 15 | `(rpgetvar 'flow-time)` | OK，dat 00000 返回 `0` |
| 16 | `/file/start-transcript "<file>"` / `/file/stop-transcript` | OK |

## 2. 实测中踩到的陷阱（已写进代码，别改回去）

**① `iso-surface` 的值是一个"列表"，末尾必须再给一个 `()`。**
少给会挂在 `Enter real:(2) (in [m]) [()]` 这个提示符上，然后把 journal 的下一行当成答案吃掉，
后面全部错位。正确形式：

```
/surface/iso-surface x-coordinate relay-monitor () fluid_yzyg_fluid_yg () -1.2 ()
```

**② `set-batch-options` 的第二个参数（exit-on-error）必须是 `no`。**
设成 `yes` 时，第一个 non-fatal error 就会让整场退出 —— 实测被这个坑掉过一次整场。
而且 SPEC §6 要求单个 dat 失败能跳过继续，所以只能是 `no`。

**③ 没读 data 时，`/report/volume-integrals/*` 和 `/surface/iso-surface` 都不存在。**
这是踩了两次才凑齐的一条：

- 只 `read-case` 时，volume-integrals 全部报 `invalid command [volume-integrals]`；
- 同样只 `read-case` 时，建面报 `invalid command [iso-surface]`；
- `read-data` 之后，两者都正常。

所以 **`read-data` 必须排在建面和所有报告之前**。`extract.jou` 因此先读第一个 dat
再建面（建好之后跨后续 `read-data` 一直有效，不用每步重建），`probe.jou` 同理。
SPEC §4 写的"读 case（不读 dat）"在这一点上物理上做不到，已在
`make_journal.build_probe()` 的 docstring 里注明。

> 这条是靠 journal 里的 `###...###` 哨兵发现的：日志里 `###EXTRACT-CASE-OK###`
> 之后紧跟着 `invalid command [iso-surface]`，位置一目了然。哨兵别删。

**④ 不存在的命令（别写）**：`/report/volume-integrals/volume-average`、
`/report/surface-integrals/maximum`、`/report/surface-integrals/minimum` —— 这三个都报
`invalid command`。要面上的极值得换别的路子。

**⑤ 菜单不能靠 `?` 列内容。** `?` 会进 help-mode，`q` 只退出 help-mode 而不退出菜单，
连着敲会把菜单越叠越深（`//surface//report//report/surface-integrals>`）。
一律用带前导 `/` 的绝对路径命令，不要进菜单。

**⑥ 路径一律用正斜杠。** 反斜杠在 Fluent 的字符串里会被当转义。

**⑦ 报告写到"已存在的文件"时，Fluent 会多问一句，那一问会吃掉 journal 的下一行。**
这是本次最危险的一个坑，而且 `set-batch-options` 的 `confirm-overwrite=no` **挡不住**。

实测现象：`extract_area.txt` 事先存在时，
```
/report/surface-integrals/area relay-monitor () yes "<已存在的文件>"
(display "###EXTRACT-SURFACE-OK###")(newline)     <- 这一行被当成答案吃掉了
```
结果是哨兵没打印，而且文件里出现了**两段**报告内容（是追加，不是覆盖）。

冒烟只跑一步时，症状轻到只是"少了个哨兵"，很容易被忽略；
但全量 150 步时每写一次文件就吃掉一行，整条 journal 会从头错到尾。

对策（已写进代码，两道保险）：
- `make_journal.py` 生成 extract.jou 之前，先把这一轮要写的目标文件全部删掉
  （`purge_stale_outputs()`，只删 `work/` 下自己的产物，不碰结果目录）；
- `run_report.bat` 再兜一次底，清 `extract_area.txt` / `extract_transcript.txt` / `raw\*.txt`。

顺带一提：正因为 Fluent 这里是"追加"而不是"覆盖"，SPEC §6 设想的
"每量一个 txt 一直追加"其实是可行的，但要靠一个**未文档化、且带交互追问**的行为，
所以本实现仍然坚持一步一文件 —— 语义明确，不依赖这个隐式行为。

**⑧ journal 里不要留空行。** 空行在 TUI 里等于"接受默认值"。
落在主菜单上只是把菜单列一遍（日志里能看到 `display/ plot/ surface/ ...` 那几坨），
但落在某个值提示符上就会被当成答案，从此整条 journal 错位。
`make_journal._finalize()` 会把所有空行换成 `;` 注释行。

## 3. 到结果机（2020 R2）后必须做的确认 —— 逐项打勾

按顺序做，任何一项不过就停下来，别直接跑全量。

> 结果机（`你的结果机工况目录`）已确认 **license 走 24R2**，
> 而本清单里的命令就是在 24R2 上实测通过的 —— 所以**只要用 24R2 跑，整节可以跳过**。
> 下面这套只在你被迫改用 2020 R2 时才需要做。

- [ ] **A. 跑 probe**
      ```
      run_probe.bat
      ```
      （要强制用 2020 R2，先把 `config.py` 的 `FLUENT_EXE` 改成 v202 那条路径）
- [ ] **B. 查哨兵齐不齐**：`probe_run.log` 里应**按这个顺序**出现
      `###PROBE-CASE-OK###` → `###PROBE-MESHCHECK###` → `###PROBE-ZONES###`
      → `###PROBE-DATA-OK###` → `###PROBE-SURFACE###` → `###PROBE-AREA###`
      → `###PROBE-VOLUMES###` → `###PROBE-EXTENTS###`。
      **少任何一个，就是那条命令在 2020 R2 上语法不同**，去日志里找它卡在哪个提示符上。
- [ ] **C. 查 `invalid command`**：`findstr /C:"invalid command" probe_run.log` 应当为空。
- [ ] **D. 生成结论**：`run_probe.bat` 末尾会自动跑 `summarize` → 看 `ENVIRONMENT.md`。
- [ ] **E. 核对三个锚点**（本机 2024 R2 实测值，2020 R2 上应当一致）：
      监测面积 ≈ `0.0025263 m²`；`fluid_dy` ≈ `0.0274238 m³`；`fluid_gy` ≈ `0.0493249 m³`。
      对不上说明算例不是同一个，或者 zone 名映射错了。
- [ ] **F. 按 ENVIRONMENT.md 的结论填 `config.py`**（`MASS_SCALE` / `SIGN_CONVENTION` / `SYMMETRY_PLANE`）。
- [ ] **G. 走通一个时刻**：`run_report.bat`（`SINGLE_STEP_ONLY=True` 是默认值）。
      顺便拿到准确的单步耗时，用来外推全量。
- [ ] **H. 跑 SMOKE**：`SINGLE_STEP_ONLY=False` + `SMOKE=True`，再跑 `run_report.bat`。
      §7 的五条断言全 PASS 才算过。per_step 模式下还会多一条
      「V_sum 逐步变化量」——它为 0 就说明网格没真的在动，必须查。
- [ ] **I. 全量**：`SMOKE = False`，再跑 `run_report.bat`（预计数小时，挂夜）。
