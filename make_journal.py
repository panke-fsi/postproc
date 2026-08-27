# -*- coding: utf-8 -*-
"""
按 config.py 生成 Fluent journal (SPEC §6 / R4)。

    python make_journal.py probe      -> probe.jou    (环境探测，只读 case)
    python make_journal.py extract    -> extract.jou  (主提取，循环 dat)

设计要点
--------
* 不手写 150 段重复文本 —— 全部由本脚本循环生成 (SPEC §6)。
* 每个时刻、每个物理量写一个独立的小 txt 到 work/raw/ 。
  SPEC 原文是"追加写入各自的 txt"；这里改成"每量每步一个文件"，原因：
  Fluent 对已存在文件是覆盖还是追加与版本/设置相关，是不可靠的隐式行为。
  一步一文件把这个不确定性彻底消掉，且单步失败只丢一个文件，
  容错解析反而更简单 —— 与 SPEC 的意图（每量一个文件、便于容错解析）一致。
  同时仍然开 transcript 作为二次来源。
* 所有 TUI 语法均已实测（见 VERIFY_NOTE / TUI_VERIFICATION.md）。
"""

import json
import os
import re
import sys

import config as cfg

# --------------------------------------------------------------------------
# 实测状态 (SPEC R6)
# --------------------------------------------------------------------------
VERIFY_NOTE = """\
; ---------------------------------------------------------------------------
; TUI 语法实测状态 (SPEC R6)
;   本文件里的命令链已在 ANSYS Fluent 2024 R2 (build 10192) 上，
;   针对真实算例 110_beifen/FFF-1.2-1-00000.cas.gz 逐条实跑通过。
;   目标机版本是 2020 R2；本机 2020 R2 无法取得 license（ANSYS Licensing
;   Interconnect 端口 2325 未监听），因此 2020 R2 上的实测由 probe.jou
;   在结果机首跑时完成 —— probe.jou 会自检并把结论写进 probe 输出。
;   待结果机确认清单见 TUI_VERIFICATION.md。
; ---------------------------------------------------------------------------
"""

RAW_DIRNAME = "raw"

# 每个时刻要提取的量：(键, 生成命令的函数)
# 键同时是 raw 文件名前缀，report.py 按同一张表回读。
QUANTITIES = ["u", "mdot", "p", "vdy", "vgy", "vmax", "flux"]


def _fs(path):
    """Fluent TUI 里一律用正斜杠，避免 Windows 反斜杠被当转义 (实测有效)。"""
    return os.path.abspath(path).replace("\\", "/")


def _finalize(lines):
    """把空行换成 ';' 注释行后拼成 journal 文本。

    为什么不能留空行：Fluent 的 TUI 把空行当"接受默认值"。
    落在主菜单提示符上时它只是把整个菜单列一遍（实测见过，噪音而已），
    但只要哪条命令少给了一个参数、停在了值提示符上，紧跟的空行就会被当成答案，
    从此每一行都错一位，而且错得很安静。ANSYS 官方例子里也从不留空行。
    用 ';' 注释行做间隔，可读性一样，且 Fluent 直接忽略。
    """
    return "\n".join((ln if ln.strip() else ";") for ln in lines)


def _q(path):
    return '"%s"' % _fs(path)


# --------------------------------------------------------------------------
# dat 列表
# --------------------------------------------------------------------------

def _indices_for(template):
    """按模板扫 CASE_DIR，返回实际存在的编号（升序）。只读。"""
    if not template:
        return []
    pat = re.escape(template)
    # 把 "{n:05d}" 变成正则 (\d+)
    pat = re.sub(r"\\\{n(?::[^}]*)?\\\}", r"(\\d+)", pat)
    rx = re.compile("^" + pat + "$", re.IGNORECASE)

    found = []
    if os.path.isdir(cfg.CASE_DIR):
        for name in os.listdir(cfg.CASE_DIR):
            m = rx.match(name)
            if m:
                found.append(int(m.group(1)))
    found.sort()
    return found


def discover_dat_indices():
    """可用时刻编号。

    per_step 模式下必须 cas 和 dat **都在**才算可用 —— 少了 cas 就读不出
    那一步变形后的网格，体积会退回上一次读入的网格，Q(t) 会静默算错。
    """
    dats = _indices_for(cfg.DAT_TEMPLATE)
    if not cfg.per_step_cas():
        return dats
    cases = set(_indices_for(cfg.CAS_TEMPLATE))
    return [n for n in dats if n in cases]


def target_indices(dry=None):
    """按 config 决定这次要处理哪些编号。

    dry=N 时不看磁盘，直接按假想的 N 个文件名生成 —— SPEC §5 B 级干检用。
    """
    if dry:
        return list(range(cfg.DAT_FIRST, cfg.DAT_FIRST + dry))

    available = discover_dat_indices()
    mode = cfg.run_mode()

    # --- single：只走通一个时刻（第一次上新机器时用）---
    if mode == "single":
        n = cfg.PROBE_INDEX
        if n is not None and n in available:
            return [n]
        return available[len(available) // 2:len(available) // 2 + 1] or available[:1]

    # --- smoke：两个时刻，过 §7 断言 ---
    if mode == "smoke":
        wanted = cfg.smoke_indices(available)
        if available:
            missing = [n for n in wanted if n not in available]
            if missing:
                print("WARN: SMOKE 指定的编号在本机不存在: %s" % missing)
                print("      本机可用编号: %s ..." % available[:10])
                wanted = [n for n in wanted if n in available]
                if not wanted:
                    # 本机只有少量 dat（例如只有 00000）：退化为"用现有的第一个"
                    wanted = available[:1]
                    print("      退化为使用 %s（仅验证链路，数值无物理意义）" % wanted)
        return wanted

    # --- full：全部时刻 ---
    if available:
        lo = cfg.DAT_FIRST
        hi = cfg.DAT_LAST if cfg.DAT_LAST is not None else max(available)
        return [n for n in available if lo <= n <= hi]

    # 目录不可见（例如在本地生成、拿到结果机再跑）：按 config 的显式范围生成
    if cfg.DAT_LAST is None:
        raise SystemExit(
            "STOP: CASE_DIR 里找不到 dat，且 config.DAT_LAST 是 None，"
            "无法确定循环范围。\n"
            "要么在结果机上生成 journal，要么把 DAT_LAST 填成实际末编号 (SPEC R5)。")
    return list(range(cfg.DAT_FIRST, cfg.DAT_LAST + 1))


# --------------------------------------------------------------------------
# 命令片段（全部实测过）
# --------------------------------------------------------------------------

def cmd_header():
    L = []
    L.append("; ==========================================================")
    L.append("; 由 make_journal.py 自动生成 —— 不要手工编辑")
    L.append("; 修改请改 config.py 后重新生成 (SPEC R4)")
    L.append("; ==========================================================")
    L.append(VERIFY_NOTE.rstrip())
    L.append("")
    # confirm-overwrite? / exit-on-error? / hide-questions?
    # exit-on-error 必须是 no：SPEC §6 要求单个 dat 失败能跳过继续。
    # 实测：设成 yes 时首个 non-fatal error 就会整场退出。
    L.append("/file/set-batch-options no no no")
    return L


def cmd_read_case(n=None):
    return ["/file/read-case %s" % _q(cfg.case_path(n))]


def cmd_make_surface():
    """§3.4 截面污染防治：用 iso-surface 限定 cell zone，而不是无界 plane。

    实测链（缺末尾 () 会挂起等下一个 iso-value）:
      /surface/iso-surface <field> <name> () <zone> () <value> ()
    """
    zone = cfg.zone(cfg.MONITOR_RESTRICT_ZONE) if cfg.MONITOR_RESTRICT_ZONE else ""
    field = "%s-coordinate" % cfg.MONITOR_AXIS
    return ["/surface/iso-surface %s %s () %s () %s ()"
            % (field, cfg.MONITOR_SURFACE, zone, repr(float(cfg.MONITOR_VALUE)))]


def cmd_read_data(n):
    return ["/file/read-data %s" % _q(cfg.dat_path(n))]


def cmd_mark(text):
    """写进日志的哨兵，用来判断有没有提示符错位（实测有效）。"""
    return ['(display "###%s###")(newline)' % text]


def cmd_flowtime(n):
    """SPEC §6：用 dat 内部 flow-time 交叉核对时间轴。"""
    return ['(display (list "###FLOWTIME###" %d (rpgetvar \'flow-time)))(newline)' % n]


def cmd_reports(raw_dir, n):
    """一个时刻的全部报告。文件名 <qty>_<nnnnn>.txt。"""
    surf = cfg.MONITOR_SURFACE

    def out(qty):
        return _q(os.path.join(raw_dir, "%s_%05d.txt" % (qty, n)))

    L = []
    # 带符号的**穿面**速度分量 —— SPEC R2：禁止 velocity-magnitude。
    # 分量必须跟着 MONITOR_AXIS 走：平面法向是 y 时，穿过管子的是 y-velocity，
    # 报 x-velocity 就成了面内的横向流动，数值接近零。
    # 实测踩过：管子位置从 x=-1.2 改到 y=1.4 后这里仍写死 x-velocity，
    # 报出 5e-4 m/s，而云图里管内实际有 0.2 m/s 量级 —— 差了两个数量级。
    L.append("/report/surface-integrals/area-weighted-avg %s () %s-velocity yes %s"
             % (surf, cfg.MONITOR_AXIS, out("u")))
    L.append("/report/surface-integrals/mass-flow-rate %s () yes %s"
             % (surf, out("mdot")))
    L.append("/report/surface-integrals/area-weighted-avg %s () pressure yes %s"
             % (surf, out("p")))
    # SPEC §3.2：Q(t) 只能来自绕组流体域体积的时间导数
    L.append("/report/volume-integrals/volume %s () yes %s"
             % (cfg.zone("winding_dy"), out("vdy")))
    L.append("/report/volume-integrals/volume %s () yes %s"
             % (cfg.zone("winding_gy"), out("vgy")))
    # 畸变单元伪速度审计
    L.append("/report/volume-integrals/maximum %s () velocity-magnitude yes %s"
             % (cfg.zone("tank"), out("vmax")))
    # 全边界净通量（守恒审计，SPEC §3.5）
    L.append("/report/fluxes/mass-flow yes yes %s" % out("flux"))
    return L


# --------------------------------------------------------------------------
# probe.jou
# --------------------------------------------------------------------------

def build_probe():
    """探测 journal。

    SPEC §4 原文是"读 case（不读 dat）"。实测发现一个硬约束：
    Fluent 的 /report/volume-integrals/* 整个子菜单在**没有 data 时不存在**
    （只读 case 时报 "invalid command [volume-integrals]"，读了 dat 就正常）。
    而 §4 又要求探测阶段拿到绕组体积、油枕 x 范围来定 MASS_SCALE / SIGN_CONVENTION。
    所以 probe 会额外读**一个**dat（仍然只读、仍然不求解，不违反 R1）；
    没有 dat 时自动降级：只做 mesh/check + zone 清单 + 监测面面积。
    """
    avail_all = discover_dat_indices()
    # 探测时刻：优先用 discover 推荐的中段编号，避开 t=0 的零流速初始场
    n0 = cfg.PROBE_INDEX
    if n0 is None or (avail_all and n0 not in avail_all):
        n0 = avail_all[len(avail_all) // 2] if avail_all else None

    L = cmd_header()
    L += ["", "; ---- 只读探测：不求解、只写文本 (SPEC §4/R1) ----"]
    if n0 is not None:
        L += ["; 探测时刻 = %05d（per_step=%s）" % (n0, cfg.per_step_cas())]
    L += ["/file/start-transcript %s" % _q(os.path.join(cfg.WORK_DIR, "probe_transcript.txt"))]
    L += cmd_read_case(n0)
    L += cmd_mark("PROBE-CASE-OK")

    L += ["", "; ---- 域范围 -> 判定半模与对称面 ----"]
    L += ["/mesh/check"]
    L += cmd_mark("PROBE-MESHCHECK")

    L += ["", "; ---- 全部 cell / boundary zone 名与 id ----"]
    L += ["/define/boundary-conditions/list-zones"]
    L += cmd_mark("PROBE-ZONES")

    # ---- 以下全部需要 data：iso-surface 和 volume-integrals 在只读 case 时都不存在 ----
    if n0 is not None:
        L += ["", "; ---- 读一个 dat（只读、不求解）----",
              "; 实测：/surface/iso-surface 与 /report/volume-integrals/* 在没有 data 时",
              "; 都报 invalid command，所以建面和体积报告都必须排在 read-data 之后。"]
        L += cmd_read_data(n0)
        L += cmd_mark("PROBE-DATA-OK")
        L += cmd_flowtime(n0)

        L += ["", "; ---- 监测面：zone 限定的 iso-surface (SPEC §3.4) ----"]
        L += cmd_make_surface()
        L += cmd_mark("PROBE-SURFACE")

        L += ["/report/surface-integrals/area %s () yes %s"
              % (cfg.MONITOR_SURFACE,
                 _q(os.path.join(cfg.WORK_DIR, "probe_area.txt")))]
        L += cmd_mark("PROBE-AREA")

        L += ["", "; ---- 绕组流体域体积（对照 SPEC §3.6 预期）----"]
        for key, tag in (("winding_dy", "vdy"), ("winding_gy", "vgy")):
            L += ["/report/volume-integrals/volume %s () yes %s"
                  % (cfg.zone(key),
                     _q(os.path.join(cfg.WORK_DIR, "probe_%s.txt" % tag)))]
        L += cmd_mark("PROBE-VOLUMES")

        L += ["", "; ---- 油枕 / 油管 / 油箱 x 范围 -> 定 SIGN_CONVENTION (SPEC R2) ----"]
        for key, tag in (("conservator", "yz"), ("pipe", "yg"), ("tank", "yx")):
            for op in ("maximum", "minimum"):
                L += ["/report/volume-integrals/%s %s () %s-coordinate yes %s"
                      % (op, cfg.zone(key), cfg.MONITOR_AXIS,
                         _q(os.path.join(cfg.WORK_DIR,
                                         "probe_%s_x%s.txt" % (tag, op[:3]))))]
        L += cmd_mark("PROBE-EXTENTS")
    else:
        L += ["", "; !! 本机没找到 dat：iso-surface / volume-integrals 都要 data 才可用，",
              "; !! 所以监测面面积、绕组体积、x 范围全部跳过。",
              "; !! 到结果机后重跑本 journal，才能定 MASS_SCALE / SIGN_CONVENTION。"]
        L += cmd_mark("PROBE-NO-DAT")

    L += ["", "/file/stop-transcript", "exit", "yes", ""]
    return _finalize(L)


# --------------------------------------------------------------------------
# extract.jou
# --------------------------------------------------------------------------

def step_targets(n):
    """一个时刻会写出的全部 raw 文件路径。"""
    raw_dir = os.path.join(cfg.WORK_DIR, RAW_DIRNAME)
    qtys = QUANTITIES + (["area"] if cfg.per_step_cas() else [])
    return [os.path.join(raw_dir, "%s_%05d.txt" % (q, n)) for q in qtys]


def step_complete(n):
    """该时刻是否已有**完整且有效**的数据 —— 断点续跑据此判断。

    两道条件：
      1. 每个量都解析得出数值（空文件、半截文件、崩在一半的残骸都不算）；
      2. per_step 模式下，**监测面面积必须 > 0**。
    第 2 条是实测踩出来的：监测面位置配错（或改了位置）时，iso-surface 切不到
    任何东西，Fluent 照样规规矩矩写出一个 area=0 的报告文件 —— 文件在、能解析、
    于是被当成"这步跑过了"永久缓存下来。面积为 0 意味着这个面上的流速/流量/压力
    全都是无意义的 0，绝不能算完成。
    """
    from fluent_parse import parse_report
    vals = {}
    for path in step_targets(n):
        v = parse_report(path)
        if v is None:
            return False
        vals[os.path.basename(path).split("_")[0]] = v
    if cfg.per_step_cas() and vals.get("area", 0) <= 0:
        return False
    return True


def build_step(n):
    """单个时刻的 journal —— 供 run_extract.py 一个时刻起一个 Fluent 进程用。

    为什么不能把 151 步塞进一个会话里循环（原来就是那么做的，实测崩了）：
    这个算例带 dynamic zones (fsi_gy/fsi_dy) + many-to-many mesh interface，
    **在同一个 Fluent 会话里连续 read-case 会 SIGSEGV** ——
    实测第 1 个时刻完整跑完（哨兵齐全、数据正常），读第 2 个 cas 时进程段错误：
        ###STEP-00000-DONE###
        Node 999999: Process 31648: Received signal SIGSEGV.
    一个时刻一个进程就没有状态累积，每个进程都是"干净地读一次 case"，
    而这个动作已经被 probe 和单时刻运行反复证明是稳的。
    代价是每步多付一次 Fluent 启动（~20-40 秒），相对于读一个几百 MB 的
    cas 本来就要几分钟，占比不大；换来的是崩一步不影响其余步。

    不开 transcript：每个进程的输出由 run_extract.py 单独收到
    work/logs/step_NNNNN.log，再汇总成 extract_transcript.txt。
    """
    raw_dir = _fs(os.path.join(cfg.WORK_DIR, RAW_DIRNAME))
    L = cmd_header()
    L += ["", "; ===== 单时刻提取 step %05d =====" % n]
    L += cmd_read_case(n)
    L += cmd_read_data(n)
    L += cmd_mark("STEP-%05d-DATA" % n)
    L += cmd_flowtime(n)
    if cfg.per_step_cas():
        L += cmd_make_surface()
        L += ["/report/surface-integrals/area %s () yes %s"
              % (cfg.MONITOR_SURFACE,
                 _q(os.path.join(raw_dir, "area_%05d.txt" % n)))]
        L += cmd_mark("STEP-%05d-SURF" % n)
    else:
        L += cmd_make_surface()
        L += ["/report/surface-integrals/area %s () yes %s"
              % (cfg.MONITOR_SURFACE,
                 _q(os.path.join(cfg.WORK_DIR, "extract_area.txt")))]
        L += cmd_mark("STEP-%05d-SURF" % n)
    L += cmd_reports(raw_dir, n)
    L += cmd_mark("STEP-%05d-DONE" % n)
    L += ["", "exit", "yes", ""]
    return _finalize(L)


def purge_stale_outputs(indices):
    """删掉本次要写的目标文件，保证 Fluent 每次写的都是"新文件"。

    这是实测踩出来的坑，很隐蔽：
    `/report/.../area <surf> () yes "<file>"` 在目标文件**已存在**时，
    Fluent 会多问一句，而那一问会把 journal 的**下一行**当成答案吃掉。
    实测现象：`###EXTRACT-SURFACE-OK###` 哨兵消失了，而 extract_area.txt
    里出现了两段内容（旧的 + 新的，是追加不是覆盖）。
    在只有一步的冒烟里只是少个哨兵；跑 150 步的全量时，
    每一次写文件都会吃掉一行，整条 journal 会从头错到尾。

    注意 set-batch-options 的 confirm-overwrite=no 挡不住这个 ——
    唯一可靠的办法就是写之前保证目标文件不存在。
    只删 work/ 下自己的产物，绝不碰结果目录 (SPEC R1)。
    """
    raw_dir = os.path.join(cfg.WORK_DIR, RAW_DIRNAME)
    victims = [os.path.join(cfg.WORK_DIR, "extract_area.txt"),
               os.path.join(cfg.WORK_DIR, "extract_transcript.txt")]
    for n in indices:
        for q in QUANTITIES + ["area"]:
            victims.append(os.path.join(raw_dir, "%s_%05d.txt" % (q, n)))

    removed = 0
    for p in victims:
        if os.path.exists(p):
            try:
                os.remove(p)
                removed += 1
            except OSError as exc:
                raise SystemExit(
                    "STOP: 删不掉旧的输出 %s (%s)。\n"
                    "留着它会让 Fluent 的覆盖追问吃掉 journal 的下一行 —— "
                    "宁可停下，也不要带着它跑 (SPEC R5)。" % (p, exc))
    return removed


def build_extract(indices, mode="FULL"):
    raw_dir = os.path.join(cfg.WORK_DIR, RAW_DIRNAME)
    os.makedirs(raw_dir, exist_ok=True)

    L = cmd_header()
    L += ["", "; 模式: %s   时刻数: %d" % (mode, len(indices))]
    L += ["/file/start-transcript %s"
          % _q(os.path.join(cfg.WORK_DIR, "extract_transcript.txt"))]

    if cfg.per_step_cas():
        # ---------------- per_step：每个时刻一对 cas+dat ----------------
        # 动网格算例把**变形后的网格坐标**存在当步的 cas 里，所以每步都得重读 cas，
        # 否则体积报告读到的是上一次载入的网格，V_dy/V_gy 会静默算错、Q(t) 跟着废掉。
        # 代价：每步都要付一次 case 读入时间（本机 573 MB 的 cas 约 3 分钟）。
        #
        # 关键顺序约束（两条都是实测出来的）：
        #   1. read-case 会**清掉已建的 surface**，所以监测面必须每步重建；
        #   2. iso-surface 和 volume-integrals 在没读 data 时都不存在，
        #      所以建面必须排在 read-data 之后。
        # 于是每步固定是：read-case -> read-data -> 建面 -> 报告。
        L += ["", "; ---- per_step 模式：每步 cas+dat，监测面每步重建 ----"]
        for n in indices:
            L += ["", "; ================= step %05d =================" % n]
            L += cmd_read_case(n)
            L += cmd_read_data(n)
            L += cmd_mark("STEP-%05d-DATA" % n)
            L += cmd_flowtime(n)
            L += cmd_make_surface()
            # 每步都量一次面积：网格在动，万一某步 x=-1.2 不再切到管子里，
            # 面积会立刻变样 —— 不量就会拿着废掉的面继续报数，而且报得很安静。
            L += ["/report/surface-integrals/area %s () yes %s"
                  % (cfg.MONITOR_SURFACE,
                     _q(os.path.join(_fs(raw_dir), "area_%05d.txt" % n)))]
            L += cmd_mark("STEP-%05d-SURF" % n)
            L += cmd_reports(_fs(raw_dir), n)
            L += cmd_mark("STEP-%05d-DONE" % n)
    else:
        # ---------------- single：一个 cas 配 N 个 dat ----------------
        L += ["", "; ---- case 只读一次 ----"]
        L += cmd_read_case()
        L += cmd_mark("EXTRACT-CASE-OK")

        # 实测：/surface/iso-surface 和 /report/volume-integrals/* 一样，
        # 在"只读 case、没读 data"时不存在（报 invalid command [iso-surface]）。
        # 所以必须先读第一个 dat，再建监测面；建好之后跨 read-data 一直有效。
        first = indices[0]
        L += ["", "; ---- 先读第一个 dat：建监测面需要 data 已加载（实测约束）----"]
        L += cmd_read_data(first)
        L += cmd_mark("EXTRACT-FIRSTDATA-OK")

        L += ["", "; ---- 监测面创建一次，之后每步复用 ----"]
        L += cmd_make_surface()
        L += ["/report/surface-integrals/area %s () yes %s"
              % (cfg.MONITOR_SURFACE,
                 _q(os.path.join(cfg.WORK_DIR, "extract_area.txt")))]
        L += cmd_mark("EXTRACT-SURFACE-OK")

        for i, n in enumerate(indices):
            L += ["", "; ================= step %05d =================" % n]
            if i == 0:
                # 第一个 dat 上面已经读过了，不重复读
                L += ["; (data 已在建面时读入，跳过重复 read-data)"]
            else:
                L += cmd_read_data(n)
            L += cmd_mark("STEP-%05d-DATA" % n)
            L += cmd_flowtime(n)
            L += cmd_reports(_fs(raw_dir), n)
            L += cmd_mark("STEP-%05d-DONE" % n)

    L += ["", "/file/stop-transcript", "exit", "yes", ""]
    return _finalize(L)


def write_manifest(indices):
    """report.py 用它知道该找哪些文件、哪些缺了。"""
    man = {
        "mode": cfg.run_mode().upper(),
        "indices": indices,
        "quantities": QUANTITIES,
        "raw_dir": os.path.join(cfg.WORK_DIR, RAW_DIRNAME),
        "dt": cfg.DT,
        "case": cfg.case_path(indices[0] if indices else None),
        "monitor_surface": cfg.MONITOR_SURFACE,
        "zones": cfg.ZONES,
        # per_step 模式下每步都量一次监测面面积，report.py 据此多做一项审计
        "per_step_cas": cfg.per_step_cas(),
        "area_per_step": cfg.per_step_cas(),
    }
    path = os.path.join(cfg.WORK_DIR, "manifest.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(man, f, indent=2, ensure_ascii=False)
    return path


# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# ENVIRONMENT.md —— 由 probe 产物自动生成 (SPEC §2/§4)
# --------------------------------------------------------------------------

def _fmt(v, unit="", nd=6):
    return "—" if v is None else ("%.*g %s" % (nd, v, unit)).strip()


def _transcript_candidates():
    """probe.jou 写 probe_transcript.txt；开发期的手工会话写在各种 *_log.txt 里。"""
    names = ["probe_transcript.txt", "explore_log.txt", "chain_log.txt",
             "chain2_log.txt", "extract_run.log"]
    return [os.path.join(cfg.WORK_DIR, n) for n in names]


def summarize():
    from fluent_parse import (parse_report, parse_domain_extents,
                              parse_zone_table)

    W = cfg.WORK_DIR
    P = lambda n: parse_report(os.path.join(W, n))

    area = P("probe_area.txt")
    v_dy, v_gy = P("probe_vdy.txt"), P("probe_vgy.txt")
    ext, zones = {}, []
    for cand in _transcript_candidates():
        if not ext:
            ext = parse_domain_extents(cand)
        if not zones:
            zones = parse_zone_table(cand)

    # --- 判定 ---
    lines = []
    A = lines.append
    A("# ENVIRONMENT.md —— 探测结论（由 `python make_journal.py summarize` 自动生成）")
    A("")
    A("生成时间: %s" % __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
    A("")
    A("> 本文件记录的是**实测值**。换算例/换机器后重跑 probe.jou 再跑 summarize，")
    A("> 然后把结论手工填进 config.py —— SPEC §4 要求人工确认，脚本不自动改 config。")
    A("")

    A("## 1. 算例与文件")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A("| CASE_DIR | `%s` |" % cfg.CASE_DIR)
    A("| case | `%s` |" % cfg.CASE_FILE)
    A("| dat 模板 | `%s` |" % cfg.DAT_TEMPLATE)
    avail = discover_dat_indices()
    if avail:
        A("| dat 实际编号 | %d 个，%d … %d |" % (len(avail), avail[0], avail[-1]))
        gaps = [n for n in range(avail[0], avail[-1] + 1) if n not in set(avail)]
        A("| dat 缺号 | %s |" % ("无" if not gaps else "%d 个: %s%s"
                                 % (len(gaps), gaps[:12],
                                    " …" if len(gaps) > 12 else "")))
    else:
        A("| dat 实际编号 | **本机没有 dat** → A/B 级测试模式 (SPEC §5) |")
    A("")

    A("## 2. 域范围与对称面")
    A("")
    if ext:
        A("| 轴 | min [m] | max [m] |")
        A("|---|---|---|")
        for k in ("x", "y", "z"):
            if k in ext:
                A("| %s | %.6g | %.6g |" % (k, ext[k][0], ext[k][1]))
        A("")
        sym = None
        for k in ("x", "y", "z"):
            if k in ext:
                lo, hi = ext[k]
                span = abs(hi - lo)
                if span > 0 and (abs(hi) < 1e-6 * span or abs(lo) < 1e-6 * span):
                    sym = k
                    break
        if sym:
            A("**判定**：`%s` 轴一端贴着 0 → 对称面是 **%s = 0**，半模。" % (sym, sym))
            A("→ config.SYMMETRY_PLANE = \"%s\"（当前配置: %s）"
              % (sym, cfg.SYMMETRY_PLANE))
        else:
            A("**判定**：没有哪个轴贴 0，可能不是半模，或对称面不在坐标原点 —— 需人工确认。")
    else:
        A("没抓到 Domain Extents（probe 的 /mesh/check 输出）。")
    A("")

    A("## 3. 监测截面")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A("| 位置 | %s = %g m |" % (cfg.MONITOR_AXIS, cfg.MONITOR_VALUE))
    A("| 限定 zone | `%s` |" % cfg.ZONES.get(cfg.MONITOR_RESTRICT_ZONE))
    A("| **实测面积** | **%s m²** |" % _fmt(area, nd=9))
    A("| 名义半截面 πr²/2 | %.6g m² |" % cfg.AREA_HALF)
    A("| 名义整截面 πr² | %.6g m² |" % cfg.AREA_FULL)
    if area:
        dh = area / cfg.AREA_HALF - 1.0
        df = area / cfg.AREA_FULL - 1.0
        if abs(dh) <= cfg.AREA_TOL:
            A("")
            A("**判定**：与半截面差 %+.2f%% → 截面被对称面切半 → **MASS_SCALE = 2.0**"
              % (dh * 100))
        elif abs(df) <= cfg.AREA_TOL:
            A("")
            A("**判定**：与整截面差 %+.2f%% → 整管在半域内 → **MASS_SCALE = 1.0**"
              % (df * 100))
        else:
            A("")
            A("**判定**：两者都不匹配（半截面 %+.1f%%，整截面 %+.1f%%）→ "
              "疑似截到别的域，按 SPEC §3.4 必须先处理再继续。" % (dh * 100, df * 100))
        A("")
        A("当前 config.MASS_SCALE = %s" % cfg.MASS_SCALE)
    A("")

    A("## 4. 绕组流体域体积（对照 SPEC §3.6）")
    A("")
    A("| zone | 实测 [m³] | SPEC 预期 | 偏差 |")
    A("|---|---|---|---|")
    for nm, val, nom in (("fluid_dy", v_dy, cfg.V_DY_NOMINAL),
                         ("fluid_gy", v_gy, cfg.V_GY_NOMINAL)):
        dev = "—" if val is None else "%+.2f%%" % ((val / nom - 1) * 100)
        A("| `%s` | %s | %.4g ±%d%% | %s |"
          % (nm, _fmt(val, nd=9), nom, cfg.V_TOL * 100, dev))
    A("")

    A("## 5. 符号约定 (SPEC R2)")
    A("")
    rng = {}
    for tag, key in (("yz", "conservator"), ("yg", "pipe"), ("yx", "tank")):
        lo = P("probe_%s_xmin.txt" % tag)
        hi = P("probe_%s_xmax.txt" % tag)
        rng[tag] = (lo, hi)
        A("- `%s` (%s): %s ∈ [%s, %s]"
          % (cfg.ZONES.get(key, "?"), key, cfg.MONITOR_AXIS, _fmt(lo), _fmt(hi)))
    A("")
    yz, yx = rng.get("yz"), rng.get("yx")
    if yz and yx and None not in yz and None not in yx:
        yz_mid = 0.5 * (yz[0] + yz[1])
        yx_mid = 0.5 * (yx[0] + yx[1])
        sign = -1 if yz_mid < yx_mid else +1
        ax = cfg.MONITOR_AXIS
        A("**判定**：油枕中心 %s=%.4g，油箱中心 %s=%.4g → 「油箱→油枕」是 %s 方向"
          % (ax, yz_mid, ax, yx_mid, ("-" if sign < 0 else "+") + ax))
        A("→ **SIGN_CONVENTION = %+d**（当前配置: %s）" % (sign, cfg.SIGN_CONVENTION))
        A("")
        A("监测面 %s=%g 是否落在油管内: %s"
          % (cfg.MONITOR_AXIS, cfg.MONITOR_VALUE,
             "是" if rng["yg"][0] is not None
                     and rng["yg"][0] <= cfg.MONITOR_VALUE <= rng["yg"][1]
             else "**否 —— 必须修正 MONITOR_VALUE**"))
    A("")

    if zones:
        A("## 6. Zone 清单")
        A("")
        A("| id | name | type | kind |")
        A("|---|---|---|---|")
        for z in zones:
            A("| %d | `%s` | %s | %s |" % (z["id"], z["name"], z["type"], z["kind"]))
        A("")

    A("## 7. 需要人工填进 config.py 的结论")
    A("")
    A("```python")
    A("MASS_SCALE      = %s" % cfg.MASS_SCALE)
    A("SIGN_CONVENTION = %s" % cfg.SIGN_CONVENTION)
    A("SYMMETRY_PLANE  = %r" % cfg.SYMMETRY_PLANE)
    A("```")
    A("")

    path = os.path.join(cfg.HERE, "ENVIRONMENT.md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))

    # 把**实测值**直接打到屏幕上并当场判定 —— 不必再去翻 ENVIRONMENT.md。
    # 之前 run_probe.bat 末尾打的是写死的期望值，看着像结果其实不是，容易误判。
    def _vd(val, target, tol, unit=""):
        if val is None:
            return "-", "没量到"
        d = val / target - 1.0
        return ("%.6g %s" % (val, unit)).strip(),                ("%+.1f%%  %s" % (d * 100, "OK" if abs(d) <= tol else "** 偏差过大 **"))

    ax = cfg.MONITOR_AXIS
    print("")
    print("=" * 62)
    print(" 实测锚点（这才是本次量到的值）")
    print("=" * 62)
    print("  监测面 %s=%g，限定 zone=%s"
          % (ax, cfg.MONITOR_VALUE, cfg.ZONES.get(cfg.MONITOR_RESTRICT_ZONE)))
    v, r = _vd(area, cfg.AREA_HALF, cfg.AREA_TOL, "m2")
    print("  截面积   : %-20s vs 半截面 %.6g   %s" % (v, cfg.AREA_HALF, r))
    for nm, val, nom in (("V_dy", v_dy, cfg.V_DY_NOMINAL),
                         ("V_gy", v_gy, cfg.V_GY_NOMINAL)):
        v, r = _vd(val, nom, cfg.V_TOL, "m3")
        print("  %-8s : %-20s vs 预期   %.4g     %s" % (nm, v, nom, r))
    lo, hi = P("probe_yg_xmin.txt"), P("probe_yg_xmax.txt")
    if lo is not None and hi is not None:
        print("  油管 %s 范围: [%.4g, %.4g]   监测面 %s=%g 落在管内: %s"
              % (ax, lo, hi, ax, cfg.MONITOR_VALUE,
                 "是" if lo <= cfg.MONITOR_VALUE <= hi else "** 否！位置不对 **"))
    print("=" * 62)
    if area and abs(area / cfg.AREA_HALF - 1) <= cfg.AREA_TOL:
        print(" 截面积对得上 -> 可以跑 run_report.bat")
    else:
        print(" ** 截面积对不上，先别跑全量。检查 MONITOR_AXIS / MONITOR_VALUE **")
    print("=" * 62)

    return path


def main():
    cfg.ensure_dirs()
    what = (sys.argv[1] if len(sys.argv) > 1 else "extract").lower()

    if what == "summarize":
        print("wrote %s" % summarize())
        return

    if what == "probe":
        cfg.assert_paths_ok()
        text = build_probe()
        out = os.path.join(cfg.HERE, "probe.jou")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("wrote %s  (%d lines)" % (out, text.count("\n")))
        avail = discover_dat_indices()
        if avail:
            n0 = cfg.PROBE_INDEX
            if n0 is None or n0 not in avail:
                n0 = avail[len(avail) // 2]
            print("模式: %s   可用时刻 %d 个"
                  % ("per_step (每步一对 cas+dat)" if cfg.per_step_cas()
                     else "single (一个 cas + N 个 dat)", len(avail)))
            print("probe 读第 %05d 步的 cas+dat，只读、不求解 (SPEC R1)" % n0)
        else:
            print("没找到 dat：probe 降级为 mesh/zone 探测。"
                  "先跑 run_discover.bat 确认路径 (SPEC R1)")
        return

    if what == "extract":
        # extract 依赖 probe 结论，没填就停 (SPEC R5)
        if "--dry" not in sys.argv:
            cfg.assert_paths_ok()
        cfg.assert_ready_for_extract()

        dry = None
        if "--dry" in sys.argv:
            i = sys.argv.index("--dry")
            dry = int(sys.argv[i + 1]) if i + 1 < len(sys.argv) else 150

        indices = target_indices(dry)
        if not indices:
            raise SystemExit("STOP: 没有可处理的 dat 编号。")
        mode = "DRY" if dry else cfg.run_mode().upper()

        # --- 断点续跑（只在 FULL 档）---
        # 151 步挂夜，中途 license 抖一下 / Fluent 崩了都可能死在半路。
        # 重跑时把已有完整数据的时刻跳过：既省几小时，也避免 purge 把
        # 已完成的成果删掉重来。判定标准 = 该时刻的每个量都解析得出数值
        # （空文件/半截文件都算没完成）。single/smoke 不跳 —— 那两档本来
        # 就是要"重新验证"，缓存反而掩盖问题。
        all_indices = list(indices)
        if mode == "FULL":
            from fluent_parse import parse_report as _pr
            raw_dir = os.path.join(cfg.WORK_DIR, RAW_DIRNAME)
            qtys = QUANTITIES + (["area"] if cfg.per_step_cas() else [])
            done = [n for n in indices
                    if all(_pr(os.path.join(raw_dir, "%s_%05d.txt" % (q, n)))
                           is not None for q in qtys)]
            if done:
                indices = [n for n in indices if n not in set(done)]
                print("断点续跑: %d 个时刻已有完整数据，跳过；还剩 %d 个要跑"
                      % (len(done), len(indices)))
                if not indices:
                    print("全部时刻都已完成 —— 直接出报告即可（Fluent 这一步会空跑）。")

        if not dry:
            # 干检不落盘、不该动真实产物。只清理**这一趟要跑**的时刻。
            n_rm = purge_stale_outputs(indices)
            if n_rm:
                print("清理了 %d 个上次的输出文件"
                      "（留着会让 Fluent 的覆盖追问吃掉 journal 下一行）" % n_rm)
        if indices:
            text = build_extract(indices, mode)
        else:
            # 断点续跑发现全部完成：给 Fluent 一个"进去就退"的空 journal。
            # 哨兵不能省 —— run_report.bat 靠日志里有没有 ###STEP 判断
            # Fluent 是不是启动就死了，空跑也得给它一个。
            text = _finalize(cmd_header()
                             + cmd_mark("STEP-SKIP-ALL-DONE")
                             + ["exit", "yes"])
        out = os.path.join(cfg.HERE,
                           "extract_dry.jou" if dry else "extract.jou")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("wrote %s  (%d lines)" % (out, text.count("\n")))
        # 把"这一趟到底跑哪些时刻"打明白 —— 光看模式名会误判
        if len(indices) <= 12:
            which = ", ".join("%05d" % n for n in indices)
        else:
            which = "%s … %s（共 %d 个）" % (
                ", ".join("%05d" % n for n in indices[:4]),
                ", ".join("%05d" % n for n in indices[-2:]), len(indices))
        print("RUN_MODE = %s   ->   本次处理 %d 个时刻: %s"
              % (mode, len(indices), which))
        if mode != "FULL" and not dry:
            avail_n = len(discover_dat_indices())
            print("提示: 本算例共有 %d 个可用时刻。要全跑，把 config.py 的 "
                  "RUN_MODE 改成 \"full\"。" % avail_n)
        if dry:
            # 干检不碰 manifest.json —— 否则会把真实运行的清单覆盖掉
            print("DRY 模式：只出 journal 供静态审查，不写 manifest.json")
        else:
            # manifest 必须列**全部**时刻（含断点续跑跳过的），
            # report.py 是按 manifest 收数的，只列增量会把已完成的丢掉
            print("wrote %s" % write_manifest(all_indices))
        return

    raise SystemExit(
        "用法: python make_journal.py [probe|extract|summarize]\n"
        "  probe              生成 probe.jou（探测用，只读）\n"
        "  extract            生成 extract.jou（主提取）\n"
        "  extract --dry 150  按假想的 150 个文件名生成，供静态审查 (SPEC §5 B 级)\n"
        "  summarize          读 probe 产物 -> 写 ENVIRONMENT.md")


if __name__ == "__main__":
    main()
