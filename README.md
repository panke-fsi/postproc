# postproc —— 变压器 FSI 算完之后的「提取 · 出图 · 断言」流水线

**把 Fluent 算完的一堆 cas/dat，一路走到一份可以直接进论文的 HTML 报告 ——
三个 `.bat` 双击到底，中间不需要编辑任何文件。**

原先是在 Fluent GUI 里逐个时刻点面平均、拷数、贴 Excel、再手工画图。
现在**全部时刻一趟跑完**（每个时刻起一个短命 Fluent 进程，崩一步不影响其余，
Ctrl-C 可续跑），产出 `results.csv` + 6 张 300 dpi 图 + 自包含 `report.html`，
并自带 **5 条硬断言**（SPEC §7，均为 blocking）：
监测面面积 / 数据行数 / 面平均速度量级 /
绕组体积 V_dy·V_gy 对标称值 / 质量流一致性 mdot÷(u·ρ·A)。
**断言不过就明写 FAIL**，
不让一份"看起来合理"的报告混进论文。

对 cas/dat **全程只读**：不写入、不改名、不触发求解。

---

## 怎么跑 —— 三步，全部双击运行

把整个 `postproc` 文件夹拷到结果机的任意位置（放哪都行，脚本自己定位），
然后**按顺序双击这三个 .bat**。中间不需要你编辑任何文件。

```
① run_discover.bat     几秒钟   只扫文件，不启动 Fluent
② run_probe.bat        几分钟   读一对 cas+dat，只读不求解
③ run_report.bat       看设置   提取 + 出图 + 出报告
```

---

## ① run_discover.bat —— 探路

自己去查：

- 这台机器装了哪几个 Fluent（默认用**最新版**，你说 license 是 24R2，正好对）
- Python 在不在、`numpy` / `matplotlib` 缺不缺（**缺了会自动联网装**）
- 项目底下 cas/dat 叫什么、编号到几、有没有缺号、单个多大
- **每步一个 cas，还是一个 cas 配 N 个 dat** —— 这决定后面提取的结构
- **直接从 cas 文件里把 zone 名读出来并自动认角色**（绕组 / 油箱 / 油管 / 油枕），
  不启动 Fluent，几秒钟

产出 **`DISCOVERY.md`**（人看的）和 `work\discovered.json`（后面的脚本自动读）。

> ### 换工况：改一行，然后三个 bat 重跑一遍
>
> ```python
> PROJECT_ROOT = r"D:\你的\新工况\路径"     # config.py 顶上，改这一行
> ```
> 然后 **① run_discover.bat → ② run_probe.bat → ③ run_report.bat** 依次跑。
> 换工况时前两个**必须**重跑（要重新认 cas/dat 命名、重新实测 zone 和几何），
> 只有"同一工况调跑多少步"时才可以只跑第三个。
>
> **旧数据不会串味**：`work\raw\` 里带算例指纹，发现里面躺的是别的算例的数据，
> 会整个归档到 `work\raw_archived_<时间戳>\`（不删除）再从空目录开始，
> 并在屏幕上大声告诉你。`report.py` 另有一道交叉校验：数据来源和 config
> 指向的算例对不上就直接 FAIL，不会拿甲工况的数据出乙工况的报告。
>
> **跑完必看 `ENVIRONMENT.md` 的三个锚点**（面积 / V_dy / V_gy）——
> 同一模型换工况应该和上次几乎一样；差很多说明模型本身变了，
> 那就得回头确认 §5 里那几个跟几何绑定的常数。

> ### 换工况改哪（细则）
>
> 项目路径**没有内置默认值** —— 仓库里不出现任何一台机器的真实路径。三种给法都行：
> ```
> run_discover.bat --root "D:\你的\工况路径"
> ```
> 或者设环境变量 `POSTPROC_PROJECT_ROOT`，又或者改 `config.py` 顶上的 `PROJECT_ROOT` 那一行。
>
> **zone 名、cas/dat 命名规律、Fluent 路径全都会跟着重新识别**，不用手动跟着改。
> 只有当新工况的 zone 命名规律变了（五个角色没全认出来），
> `DISCOVERY.md` 的 **3b 节**才会列出全部 cell zone 并明确告诉你要手工填哪几个 ——
> 认不全时它**不会瞎猜**，会退回默认值并提醒你。

**跑完先看 `DISCOVERY.md`**，确认它认出来的 cas/dat 模板和时刻数是对的，再往下走。

## ② run_probe.bat —— 探测算例

用 Fluent 读**一对** cas+dat（自动挑中段的时刻，避开 t=0 的零流速初始场），
全程只读、不求解、不碰你的结果文件。

产出 **`ENVIRONMENT.md`**，里面有 zone 实名清单、域范围、监测面面积、绕组体积，
以及 `MASS_SCALE` / `SIGN_CONVENTION` / `SYMMETRY_PLANE` 三个判定。

**跑完核对这三个锚点**（这是确认「算例身份没认错、zone 映射没搞反」的唯一办法）：

| 量 | 期望值 |
|---|---|
| 监测面面积 | ≈ 0.0025263 m² |
| V_dy | ≈ 0.02742 m³ |
| V_gy | ≈ 0.04932 m³ |

对得上就把 `ENVIRONMENT.md` 第 7 节那三行填进 `config.py`（通常跟现有值一样，不用动）。
**对不上就停下来找我**，别往下跑——多半是 zone 名不同或监测面位置要调。

## ③ run_report.bat —— 提取 + 出报告

跑几个时刻，**只由 `config.py` 里的一行决定**：

```python
RUN_MODE = "single"   # 1 个时刻，几分钟 —— 验证链路通、拿单步耗时
RUN_MODE = "smoke"    # 2 个时刻，十几分钟 —— 过 §7 五条断言（默认）
RUN_MODE = "full"     # 全部时刻，几小时 —— 挂夜跑
```

改完再双击一次 `run_report.bat` 即可，**前两个 bat 不用重跑**。

> ### 一个时刻 = 一个 Fluent 进程
>
> 本算例带 dynamic zones（`fsi_gy` / `fsi_dy`）+ many-to-many mesh interface。
> 实测：在**同一个 Fluent 会话里连续 read-case 会 SIGSEGV** ——
> 第 1 个时刻完整跑完、哨兵齐全、数据正常，读第 2 个 cas 时进程直接段错误。
> 所以每个时刻单独起一个短命进程，读完就退，没有状态可累积。
>
> 由此带来三个好处：
> - **崩一步不影响其余步**，坏步会被记下来，跑完告诉你是哪几个
> - **实时进度 + 剩余时间预估**，不再是"窗口一动不动不知死活"
> - **随时 Ctrl-C 安全退出**，已完成的时刻全部保留，重跑自动接着来

每次运行开头会明确打出这一趟到底跑哪些时刻，例如：

```
RUN_MODE = SMOKE   ->   本次处理 2 个时刻: 00050, 00100
提示: 本算例共有 151 个可用时刻。要全跑，把 config.py 的 RUN_MODE 改成 "full"。
```

对不上就是没改对，不用等跑完才发现。

> 图 2（FFT）和图 3（绕组排量 vs 管道流量，**论文的核心审计图**）是跨时刻的综合图，
> 只有 `"full"` 档才画得出来；`"single"` 档它们会被跳过，报告里会写明原因。

产出在 `output\report_YYYYMMDD_HHMM\`：`results.csv` + 6 张 300dpi PNG + 自包含 `report.html`。

---

## 想先看看报告长什么样？（不需要 Fluent，也不需要结果文件）

```
python make_fake_data.py
python report.py
```

用合成数据把整条链路跑一遍，`output\` 里就有一份完整报告可以看。
图 3 的比值应该 ≈ 1.0——那是流水线的自检。

---

## 出问题了看哪

| 症状 | 去哪 |
|---|---|
| 任何报错 / Fluent 行为古怪 | `HOWTO.md` 的「常见错」一节 |
| journal 里某条命令报 `invalid command` | `TUI_VERIFICATION.md` |
| 想知道改哪个参数 | `HOWTO.md` 的「改哪」一节 |
| 断言 FAIL 了 | 打开 `output\report_*\report.html`，审计表会写明哪一项、为什么 |

**一条红线**：这套东西对 cas/dat **只读**，从不写入、不改名、不触发求解。
你的结果文件不会被动到。
