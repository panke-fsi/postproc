# HOWTO —— 变压器 FSI 后处理流水线

三段：**怎么跑** / **改哪** / **常见错**。

这条流水线对结果文件是**只读**的：只 `read-case` / `read-data`，从不写、不改名、不求解
(SPEC R1)。所有产物都落在 `postproc\work\` 和 `postproc\output\` 里。

---

## 一、怎么跑

日常操作看 [README.md](README.md)：三个 .bat 按顺序双击就完了。这一节是细节展开。

### 0. 探路（换机器 / 换算例后**第一件事**）

```bash
run_discover.bat
```

纯文件系统扫描，不启动 Fluent，几秒钟。它自己找 Fluent 路径、装缺的 Python 依赖、
认出 cas/dat 的命名规律，并判定**每步一个 cas（per_step）**还是**一个 cas 配 N 个 dat（single）**。
结论写进 `DISCOVERY.md` 和 `work\discovered.json`，`config.py` 自动读取——路径类的东西
不用手填。

路径不对时不用改文件：`run_discover.bat --root "D:\实际\路径"`。

> **per_step 为什么要单独判**：动网格算例把**变形后的网格坐标**存在每步的 cas 里。
> 这种情况下每一步都必须重读 cas，否则体积报告读到的是上一次载入的网格，
> V_dy/V_gy 会静默算错、`Q(t)` 跟着废掉。代价是每步都要付一次 case 读入时间。
> 另外 Fluent **读新 case 会清掉已建的 surface**，所以监测面得每步重建——
> `make_journal.py` 按模式自动处理，你不用管。

### 1. 探测算例

```bash
run_probe.bat
```

生成并跑 `probe.jou`（读一对 cas+dat，只读、不求解），再自动 `summarize`。
打开 `ENVIRONMENT.md`，看 **MASS_SCALE / SIGN_CONVENTION / SYMMETRY_PLANE** 三个判定，
**人工确认后**填进 `config.py`。脚本不会自己改 config —— SPEC §4 要求这一步有人过目。

> probe 会读 case + **一个** dat。之所以要读 dat，是因为实测发现 Fluent 的
> `/report/volume-integrals/*` 和 `/surface/iso-surface` 在没有 data 时**都不存在**。
> 仍然是只读，不求解。

### 2. 跑几个时刻 —— 只由 `RUN_MODE` 一行决定

```python
RUN_MODE = "single"   # 1 个时刻：验证链路通、拿单步耗时。几分钟
RUN_MODE = "smoke"    # 2 个时刻：过 §7 五条断言 + V_sum 变化检验。十几分钟
RUN_MODE = "full"     # 全部时刻：几小时，挂夜
```

改完只需再跑一次 `run_report.bat`，**前两个 bat 不用重跑**
（路径、zone、MASS_SCALE/符号这些结论已经存在 `work\discovered.json` 和 config 里）。

推荐顺序：`single` → `smoke` → `full`。冒烟五条断言全 PASS 才谈得上跑全量。

每次运行开头会打出这一趟的真实时刻清单：

```
RUN_MODE = SMOKE   ->   本次处理 2 个时刻: 00050, 00100
提示: 本算例共有 151 个可用时刻。要全跑，把 config.py 的 RUN_MODE 改成 "full"。
```

> 这里原本是 `SMOKE` / `SINGLE_STEP_ONLY` 两个布尔量，语义重叠，
> `SINGLE_STEP_ONLY` 优先级更高会**静默盖掉** `SMOKE` ——
> 实际踩过：改了 `SMOKE=False` 却还是只跑 1 个时刻，日志还打出
> 「1 个时刻, 模式=FULL」这种自相矛盾的话。所以合并成了一个 `RUN_MODE`。

它会依次做：生成 `extract.jou` → 清理上次的原始输出 → Fluent 批处理提取 → 解析出图出报告。

**§7 的五条断言必须全 PASS**（监测面面积、流速量级、两个绕组体积、mdot 一致性）。
任一 FAIL，`run_report.bat` 会以非零码退出并打出 STOP 横幅 —— 这时**不要**跑全量，
先看 `output\report_*\report.html` 的审计表。

### 3. 全量

冒烟全过之后：

```python
SMOKE = False
```

```bash
run_report.bat
```

约 150 个 dat，每个都要 `read-data` 一次，是 IO 密集型，预计数小时，建议挂夜。

### 4. 只重出图（不重跑 Fluent）

原始 txt 已经在 `work\raw\` 里的话：

```bash
python report.py
```

### 5. 结构侧数据 (SPEC §9)

两条路，自动择一：

- **首选** `ansys-dpf-core` 读 `.rst`：在 `config.py` 里设 `RST_FILE`，并填
  `STRUCT_NAMED_SELECTIONS`（优先）或 `STRUCT_COORD_BOXES`（坐标窗选备用）。
- **降级接口**：装不上 dpf 就从 Mechanical 手工导出 CSV，放进 `postproc\structure_input\`。

  导出步骤：Mechanical 里对顶饼/底饼/中部饼各插一个 **Directional Deformation (Z Axis)**
  探针、对上下压板固定面各插一个 **Force Reaction** 探针 → 右键 →
  *Export Text File* → 存成 CSV。合并成一个文件，表头必须是：

  ```
  t_ms,uz_top,uz_bottom,uz_mid,Fz_react_top,Fz_react_bottom
  ```

  位移单位 mm、力单位 N。没有这个文件时，报告会自动跳过图 4 并在日志里记一笔。

### 6. 本地没有结果文件时怎么自测（A 级，SPEC §5）

```bash
python make_fake_data.py      # 合成 150 个时刻的"Fluent 报告"原始 txt
python report.py
```

合成器**不是**直接吐 `results.csv`，而是伪造 Fluent 报告的原始格式，这样容错解析器也一起被测到。
合成数据里 `d(V_dy+V_gy)/dt` 是按管道流量构造的，所以图 3 的比值应当 ≈ 1.0；
如果不是 1.0，那是 `report.py` 的问题，不是数据的问题 —— 这是个有意设计的自检。

---

## 二、改哪

**只改 `config.py`。** 其它文件都不该为了换机器/换算例而改动 (SPEC R4)。

换机器实际上**只有一行**要改，而且多数时候连这一行都不用改：

| 变量 | 说明 |
|---|---|
| `PROJECT_ROOT` | 项目根目录。`run_discover.bat` 从这里往下扫 |

下面这些**由 `run_discover.bat` 自动填**（写在 `work\discovered.json` 里，config 自动读取），
只有在自动识别错了的时候才需要手动覆盖：

| 变量 | 说明 |
|---|---|
| `CASE_DIR` | 结果文件目录（只读） |
| `CASE_FILE` | case 文件名（single 模式用） |
| `CAS_TEMPLATE` | 每步 cas 的模板；**非 None 即 per_step 模式** |
| `DAT_TEMPLATE` | dat 命名模板，`{n:05d}` 是 5 位补零的编号 |
| `PROBE_INDEX` | 探测用的时刻（自动取中段） |
| `FLUENT_EXE` | Fluent 路径（自动选最新版） |
| `ZONES` | 五个流体域的实际 zone 名（**直接从 cas 里读出来自动映射**） |

> **zone 是怎么自动认出来的**：discover 流式解压 cas，抓里面的 `(39 (id type name))`
> 声明段，取 zone 名的**末段**来定角色 —— `fluid_dy_fluid_dy` → `dy` → 低压绕组，
> `fluid_yzyg_fluid_yg` → `yg` → 油管，`fluid_yzyg_fluid__yz` → `yz` → 油枕。
> 之所以只能取末段：后两个名字里**都**含 `yz` 和 `yg`，整名做子串匹配必然认错。
> zone 声明躺在解压流的最末尾，所以要整个走一遍，实测 825 MB 约 6 秒，可以忽略。
> 五个角色只要有一个没认出来就整份作废、退回默认值，并在 `DISCOVERY.md` 里
> 列出全部 cell zone 让你手工确认 —— **不猜** (SPEC R5)。

> 拷到新机器后即使带着旧的 `discovered.json` 也不会出错：config 载入时会检查
> 里面的路径在本机是否存在，不存在就整份作废、退回默认值，不会拿着错路径瞎跑。

### 换**工况**（同一个模型）vs 换**模型**

- **同模型、不同工况**（改载荷、改材料、改时长…）：只改 `PROJECT_ROOT`，其余全自动。
- **换了几何/网格**：下面这几个是跟几何绑死的，`run_probe.bat` 会帮你发现问题，
  但需要你手工改：

  | 变量 | 现值 | 什么时候要动 |
  |---|---|---|
  | `MONITOR_AXIS` / `MONITOR_VALUE` | `x` / `-1.2` m | 油管位置变了。`ENVIRONMENT.md` 第 5 节会明说「监测面是否落在油管内」，落不进去就报你 |
  | `PIPE_DIAMETER` | 0.080 m | 管径变了（只影响面积断言的期望值） |
  | `V_DY_NOMINAL` / `V_GY_NOMINAL` | 0.027 / 0.049 m³ | 绕组尺寸变了。不改的话体积断言会 FAIL —— 那正是提醒你该改了 |
  | `RHO_REF` / `DT` | 861.624 / 1e-3 | 换油、换时间步 |

换算例还要动：

| 变量 | 怎么定 |
|---|---|
| `ZONES` | 按 `ENVIRONMENT.md` 的 zone 清单填。注意实际 zone 名可能是 `fluid_dy_fluid_dy` 这种重复后缀，别按想当然写 |
| `MONITOR_AXIS` / `MONITOR_VALUE` | 监测截面位置，单位**米** |
| `MONITOR_RESTRICT_ZONE` | 截面限定在哪个 cell zone 内，防止切到别的域 (SPEC §3.4) |
| `PIPE_DIAMETER` | 管径，用来算面积断言的期望值 |
| `MASS_SCALE` | probe 实测面积后定：半截面→2.0，整截面→1.0 |
| `SIGN_CONVENTION` | probe 比较油枕与油箱的 x 位置后定，正 = 朝油枕 |
| `RHO_REF` / `DT` | 油密度、时间步 |

`MASS_SCALE` 和 `SIGN_CONVENTION` 初始是 `None`。没填之前 `make_journal.py extract` 和
`report.py` 会直接 STOP，不会拿默认值蒙混过去 (SPEC R5)。

### 当前算例已实测填好的值

| 变量 | 值 | 依据 |
|---|---|---|
| `MASS_SCALE` | `2.0` | 实测面积 0.0025263 m² vs πr²/2 = 0.0025133 m²，差 +0.5% → 半截面 |
| `SIGN_CONVENTION` | `-1` | 油枕 x∈[-2.194,-1.643]，油箱 x∈[-0.798,+0.797]，油枕在更负一侧 → 朝油枕是 -x |
| `SYMMETRY_PLANE` | `"y"` | domain extents 里 y ∈ [-1.2416, ~0]，上界贴 0 |

---

## 三、常见错

### Fluent / journal 相关

**「跑完第一个时刻就 `Received signal SIGSEGV` / `process exited without calling finalize`」**
已经处理掉了，但值得知道原委：本算例带 dynamic zones (`fsi_gy`/`fsi_dy`) +
many-to-many mesh interface，**在同一个 Fluent 会话里连续 `read-case` 会段错误**。
实测日志长这样：
```
###STEP-00000-DONE###                                  <- 第 1 步完整成功
<HOSTNAME> is already loaded (21.9727).
Node 999999: Process 31648: Received signal SIGSEGV.   <- 读第 2 个 cas 时崩
```
对策是 `run_extract.py` 改成**一个时刻起一个 Fluent 进程**，每个进程只读一次
case、干完就退。同时这也顺手解决了另一种可能的病因（两个大 case 同时驻留内存
导致 OOM）——两种猜想它都免疫。
不要为了"省启动时间"把它改回单会话循环。

**「`invalid command [volume-integrals]`」**
没读 data。`/report/volume-integrals/*` 整个子菜单要有 data 才存在。probe.jou 已经处理了。

**「journal 跑到一半开始满屏 `invalid command`，而且报的都是我写的下一条命令」**
提示符错位：某条命令给的参数少了，Fluent 停在提示符上，把 journal 的下一行当成了答案吃掉，
之后每一行都错一位。最常见的是 `iso-surface` 结尾少了那个 `()`。
排查办法：日志里找最后一个 `###...###` 哨兵，错位就发生在它之后那条命令。

**「第一个错误一出现整场就退出了」**
`/file/set-batch-options` 的第二个参数（exit-on-error）被设成了 `yes`。必须是 `no`。

**「Fluent 卡住不动，日志停在 `Enter real:` 之类的提示符上」**
同样是参数给少了。stdin 喂完就 EOF，Fluent 会等一个永远不来的输入。

**「输出文件已存在，后面的命令全乱了 / 某个哨兵莫名其妙没打印」**
这是最阴的一个坑：**报告写到已存在的文件时，Fluent 会多问一句，那一问会把 journal
的下一行当成答案吃掉**，而且 `set-batch-options` 的 `confirm-overwrite=no` 挡不住它。
症状：某个 `###...###` 哨兵消失，输出文件里出现两段内容（追加而非覆盖）。
只跑一步时看着只是"少个哨兵"，跑 150 步时会从某一行开始整条错位。

对策已经内建两道：`make_journal.py` 生成 journal 前会先删掉这一轮要写的目标文件，
`run_report.bat` 再兜一次底。**手工跑 journal 时记得自己先清 `work\raw\*.txt`、
`work\extract_area.txt`、`work\extract_transcript.txt`。**

**「日志里冒出一堆 `display/ plot/ surface/ ...` 的菜单列表」**
journal 里有空行。空行在 TUI 里等于"接受默认值"，落在主菜单上就把菜单列一遍。
生成器已经把空行都换成 `;` 注释行了；手工改 journal 时别加回空行。

**「ANSYS LICENSE MANAGER ERROR: Could not connect to any license server」**
本机 2020 R2 就是这个状态：FlexLM 的 1055 端口在监听，但 ANSYS Licensing Interconnect
的 2325 端口没有。2024 R2 用同一个 license server 却正常。
临时办法是把 `config.FLUENT_EXE` 指向 2024 R2（能读 2020 R2 写的 case）；
要在 2020 R2 上跑就得先把 Interconnect 服务弄起来。

### Windows / 批处理相关

**「`'run_report.bat' is not recognized`」**
本机设了 `NoDefaultCurrentDirectoryInExePath=1`，cmd 不会从当前目录找可执行文件。
用完整路径或 `.\run_report.bat`。

**「bat 一跑就报一堆 `'xxx' is not recognized`，而且 xxx 看着像中文碎片」**
`.bat` 被 cmd 按系统 ANSI 代码页（本机是 GBK）解码，UTF-8 的中文会碎成乱码，
碎片又被当成命令。所以 `run_report.bat` 是**纯 ASCII** 的，别往里加中文。
Python 和 Markdown 文件没这个问题。

**「bat 里 `cmd /c "type ... | ""%EXE%"" ..."` 报 `'""C:\Program' is not recognized`」**
batch 里 `""` 不是转义。直接用 batch 自己的管道，不要再套一层 `cmd /c`。

### 结果 / 物理相关

**「面积断言 FAIL，实测面积比期望大很多」**
截面切到别的域了（散热器管路之类）。SPEC §3.4：超出 20% 就必须先处理。
办法是把 `MONITOR_RESTRICT_ZONE` 指到正确的 cell zone，用 zone 限定的 iso-surface。

**「流速量级断言 FAIL，max|u| = 0」**
多半是只处理了 t=0 那一步。初始场速度本来就是 0，这不是流水线的错。

**「图 3 的 Q(t) 和管道流量正好差一个负号」**
`SIGN_CONVENTION` 填反了。这张图对符号极其敏感 —— 这正是它作为核心审计图的价值：
残差从 ~1% 跳到 >100% 就说明符号错了。

**「FFT 里看不到 4~5 Hz 的主峰」**
先看审计表里的 **Δf**。150 个 dat × 1 ms = 0.15 s，Δf = 1/T ≈ 6.7 Hz，
**第一个非零频点就已经 6.7 Hz 了，4.3 Hz 在原理上落不到任何频点上**。
这不是 bug，是记录长度不够。要真的分辨 4.3 Hz，需要 T ≳ 0.7 s，也就是约 700 个 dat。
报告里这项标成 WARN 而不是 FAIL —— 它不拦路，但**论文里不能拿这段 FFT 去说 4~5 Hz 主峰**。

**「scaled continuity 看着很难看」**
不作判据 (SPEC §3.5)。守恒审计看的是净质量通量残差和最大速度，审计表里都有。

---

## 附：文件都是干什么的

| 文件 | 作用 |
|---|---|
| `config.py` | **唯一**需要按机器/算例修改的文件 |
| `make_journal.py` | 生成 `probe.jou` / `extract.jou`；`summarize` 生成 `ENVIRONMENT.md` |
| `fluent_parse.py` | Fluent 报告文本的容错解析器（`report.py` 与 `make_journal.py` 共用一份） |
| `make_fake_data.py` | A 级合成数据生成器（伪造 Fluent 报告原始格式） |
| `report.py` | 解析 → `results.csv` → 6 张图 → 审计表 → 单文件 HTML |
| `run_report.bat` | 一键跑完整条链（纯 ASCII，见上面的代码页说明） |
| `probe.jou` / `extract.jou` | 生成物，别手工编辑 |
| `ENVIRONMENT.md` | 探测结论，`summarize` 自动生成 |
| `TUI_VERIFICATION.md` | R6 实测清单 + 结果机上要补验的动作 |
| `work\raw\` | Fluent 写出的原始报告 txt，一步一量一个文件 |
| `output\report_*\` | 每次运行的产出：`results.csv` + 6 张 PNG + `report.html` |
