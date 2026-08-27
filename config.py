# -*- coding: utf-8 -*-
"""
配置 —— 这是换机器时**唯一**需要修改的文件 (SPEC R4)。

而且实际上只有 §0 的 PROJECT_ROOT 一行：
  §1 路径、§2 Fluent 路径  -> run_discover.bat 自动探测，写进 work/discovered.json
  §3 zone 名、§5 折算系数  -> run_probe.bat 实测，结论写进 ENVIRONMENT.md，人工确认后填
未实测的物理判断保持 None，make_journal.py / report.py 会拒绝在 None 上继续 (SPEC R5)。

三步走：run_discover.bat -> run_probe.bat -> run_report.bat。详见 README.md。
"""

import json
import os

# 本文件所在目录 = postproc/ 根目录。不要改。
HERE = os.path.dirname(os.path.abspath(__file__))

# ==========================================================================
# §0 项目根目录 —— 换机器**只需要改这一行**
# ==========================================================================
# discover.py 会从这里往下扫，自己认出 cas/dat 的命名规律和存放目录，
# 结果写进 work/discovered.json，下面 §1 的路径自动采用，不用手填。
# 优先读环境变量，方便在不同机器之间搬运而不用改文件。
PROJECT_ROOT = os.environ.get("POSTPROC_PROJECT_ROOT") or r"D:\path\to\your\case"


def _load_discovered():
    """读 discover.py 的产出。没有、或里面的路径在本机不存在，就返回空。

    这样设计的好处：把整个文件夹拷到别的机器上，即使带着上一台机器的
    discovered.json，只要那些路径在新机器上不存在就会自动作废，
    退回下面的手工默认值，不会拿着错路径瞎跑。
    """
    path = os.path.join(HERE, "work", "discovered.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    if not d.get("case_dir") or not os.path.isdir(d["case_dir"]):
        return {}
    return d


_D = _load_discovered()

# ==========================================================================
# §1 路径 —— 由 discover.py 自动填；没跑过探路时用下面的手工默认值
# ==========================================================================

# 结果文件所在目录（cas/dat）。**只读**，脚本绝不写入 (SPEC R1)。
# 兜底值只是占位：跑过 run_discover.bat 之后这里由 discovered.json 接管；
# 没跑过、而这个占位路径又不存在时，assert_paths_ok() 会停下来让你先去探路。
CASE_DIR = _D.get("case_dir") or \
    os.path.join(PROJECT_ROOT, "case_files", "dp0", "FFF-1", "Fluent")

# case 文件名（相对 CASE_DIR）。single 模式下用它。
CASE_FILE = _D.get("case_file") or "FFF-1.2-1-00000.cas.gz"

# 每步 cas 的模板。**不是 None 就表示 per_step 模式**（动网格算例的典型存法：
# 每个时刻一对 cas+dat，变形后的网格坐标存在当步的 cas 里）。
# per_step 模式下 extract 必须每步重读 cas 并重建监测面 —— Fluent 读新 case
# 会清掉已建的 surface。make_journal.py 按这个值自动切换结构。
CAS_TEMPLATE = _D.get("cas_template")

# dat 文件名模板。{n} = 时间步编号，:05d = 5 位补零。
DAT_TEMPLATE = _D.get("dat_template") or "FFF-1.2-1-{n:05d}.dat.gz"

# 探测用的时刻编号。discover.py 取中段，避开 t=0 的零流速初始场。
PROBE_INDEX = _D.get("probe_index")

# dat 编号范围 [起, 止]，闭区间。止 = None 表示"扫描目录自动确定"。
DAT_FIRST = 0
DAT_LAST = None

# 所有产出写到这里（脚本自己的地盘，与结果目录物理隔离）。
WORK_DIR = os.path.join(HERE, "work")        # Fluent 的工作目录 + 原始 txt
OUTPUT_DIR = os.path.join(HERE, "output")    # 报告
STRUCT_INPUT_DIR = os.path.join(HERE, "structure_input")  # 降级接口：手工导出的结构 CSV

# 结构侧 .rst（ansys-dpf-core 路径用）。没有就设 None，自动降级到 CSV 接口。
RST_FILE = None

# ==========================================================================
# §2 Fluent 启动 —— 换机器改这里
# ==========================================================================

# discover.py 会自己找出机器上所有的 fluent.exe，默认采用**最新版**。
# 结果机确认用的是 24R2 的 license，所以默认行为正好对。
# 要强制换版本，把下面这行改成绝对路径即可（改完 discover 也不会覆盖它）。
FLUENT_EXE = _D.get("fluent_exe") or \
    r"C:\Program Files\ANSYS\2024R2\v242\fluent\ntbin\win64\fluent.exe"

FLUENT_DIM = "3ddp"     # 3d double precision
# -t<N> 并行核数。保守取 4：**请求超过 license 允许的并行数会直接启动失败**，
# 而读 cas 本来也不是线性加速的。核多且 license 允许时可以调大，能省一点读盘时间。
FLUENT_NPROC = 4
FLUENT_EXTRA = "-g"     # 无图形界面

# ==========================================================================
# §3 Zone 名映射 (SPEC R4：禁止在别处硬编码)
# ==========================================================================
# run_discover.bat 会**直接从 cas 文件里读出 zone 名并自动映射**（不启动 Fluent），
# 结果写进 work/discovered.json，这里自动采用 —— 换工况通常不用动。
# 五个角色只要有一个认不出来，discover 就整份不给，退回下面的默认值，
# 并在 DISCOVERY.md 里列出全部 cell zone 让你手工确认 (SPEC R5：不猜)。
#
# 自动识别的依据是 zone 名的**末段**：
#   fluid_dy_fluid_dy    -> dy -> 低压绕组
#   fluid_yzyg_fluid_yg  -> yg -> 油管
#   fluid_yzyg_fluid__yz -> yz -> 油枕
# （注意后两个名字里都含 "yz" 和 "yg"，所以只能取末段，不能整名做子串匹配）

ZONES = _D.get("zones") or {
    # 逻辑名                实际 Fluent cell zone 名（110 系列算例的默认命名）
    "winding_dy": "fluid_dy_fluid_dy",        # 低压绕组流体域
    "winding_gy": "fluid_gy_fluid_gy",        # 高压绕组流体域
    "tank":       "fluid_yx_fluid_yx",        # 油箱流体域（伪速度审计对象）
    "pipe":       "fluid_yzyg_fluid_yg",      # 继电器油管（监测截面所在）
    "conservator": "fluid_yzyg_fluid__yz",    # 油枕
}

# 监测面名（脚本在 Fluent 里创建的 surface 名，不是 case 自带的）
MONITOR_SURFACE = "relay-monitor"

# ==========================================================================
# §4 监测截面几何
# ==========================================================================

# 截面法向坐标与位置。SPEC §1：YZ 平面、x ≈ -1200 mm，Fluent 内部单位是米。
MONITOR_AXIS = "x"        # "x" | "y" | "z"
MONITOR_VALUE = -1.2      # m

# 截面限制在哪个 cell zone 内（SPEC §3.4 截面污染防治）。
# 用 iso-surface 限定 zone，比无界 plane 安全。None = 不限制（不推荐）。
MONITOR_RESTRICT_ZONE = "pipe"     # ZONES 里的逻辑名

# 管道公称直径（m），用于面积断言
PIPE_DIAMETER = 0.080

# ==========================================================================
# §5 物理常数与折算 —— probe 实测后确认
# ==========================================================================

RHO_REF = 861.624         # kg/m^3，compressible-liquid 参考密度
BULK_MODULUS = 1.4e9      # Pa
SOUND_SPEED = (BULK_MODULUS / RHO_REF) ** 0.5   # ≈ 1275 m/s

DT = 1.0e-3               # s，时间步

# 半模折算系数（SPEC §3.3）：广延量（质量流量/体积/力）×MASS_SCALE，强度量不折。
# 2.0 = 截面被对称面切半（半模）；1.0 = 整管在半域内。
# 【已实测】probe 测得监测面面积 0.0025262549 m²，名义半截面 πr²/2 = 0.0025133 m²，
#           偏差 +0.5% → 截面确实被对称面切半 → MASS_SCALE = 2.0
MASS_SCALE = 2.0

# 符号约定（SPEC R2 / §3.1）：+1 表示 +x 方向为"朝油枕"，-1 表示 -x 方向为朝油枕。
# 【已实测】油枕 fluid_yzyg_fluid__yz 的 x ∈ [-2.1943, -1.6429]
#           油箱 fluid_yx_fluid_yx   的 x ∈ [-0.7981, +0.7973]
#           监测面在 x = -1.2 —— 油枕在更负的一侧，
#           所以"油箱 -> 油枕"是 -x 方向 -> SIGN_CONVENTION = -1
SIGN_CONVENTION = -1

# 对称面（probe 由 domain extents 推断，人工确认）。"x" | "y" | "z" | None
# 【已实测】domain extents: y ∈ [-1.24155, 3.1e-15]，上界贴 0 -> 对称面是 y=0
SYMMETRY_PLANE = "y"

# ==========================================================================
# §6 运行模式与断言阈值
# ==========================================================================

# --------------------------------------------------------------------------
# 跑几个时刻 —— 全靠这一行 (SPEC §5)
# --------------------------------------------------------------------------
#   "single"  只跑 1 个时刻（PROBE_INDEX 那一步）。几分钟。
#             第一次上新机器用：验证整条链路通、拿到单步耗时。
#   "smoke"   跑 2 个时刻。十几分钟。
#             过 SPEC §7 的五条断言 + per_step 的「V_sum 逐步在变」检验。
#             这一关全 PASS 才允许跑全量。
#   "full"    跑全部时刻。几小时，挂夜。
#             图 2(FFT)、图 3(核心审计) 这些跨时刻的图只有这一档才画得出来。
#
# 原来这里是 SMOKE / SINGLE_STEP_ONLY 两个布尔量，语义重叠且
# SINGLE_STEP_ONLY 优先级更高会**静默盖掉** SMOKE ——
# 实际踩过：改了 SMOKE=False 却还是只跑 1 个时刻，日志还打出
# "1 个时刻, 模式=FULL" 这种自相矛盾的话。合成一个开关就没这个坑了。
RUN_MODE = "single"

# 只在 RUN_MODE="smoke" 时有意义。
# None = 从实际可用编号里自动挑两个（换算例后编号范围可能完全不同，
# 写死的 [1,50] 会落空）。要指定就写成 [1, 50] 这样的列表。
SMOKE_INDICES = None

_VALID_RUN_MODES = ("single", "smoke", "full")


def run_mode():
    """取 RUN_MODE 并校验，拼错了立刻报错而不是默默跑成别的档。"""
    m = str(RUN_MODE).strip().lower()
    if m not in _VALID_RUN_MODES:
        raise SystemExit(
            "STOP: config.RUN_MODE = %r 不认识。\n"
            "只能是这三个之一: %s"
            % (RUN_MODE, " / ".join('"%s"' % x for x in _VALID_RUN_MODES)))
    return m

# 单个 dat 读失败容忍：连续 MAX_CONSEC_FAIL 次失败即中止 (SPEC §6)
MAX_CONSEC_FAIL = 3

# ---- SMOKE 断言阈值 (SPEC §7) ----
AREA_HALF = 0.5 * 3.141592653589793 * (PIPE_DIAMETER / 2) ** 2   # ≈ 2.51e-3
AREA_FULL = 3.141592653589793 * (PIPE_DIAMETER / 2) ** 2         # ≈ 5.03e-3
AREA_TOL = 0.10           # ±10%
AREA_CONTAM_TOL = 0.20    # 超出 20% 判定截到别的东西 (SPEC §3.4)

U_ABS_MIN = 1e-6          # m/s
U_ABS_MAX = 0.5           # m/s

V_DY_NOMINAL = 0.027      # m^3 (半模)
V_GY_NOMINAL = 0.049      # m^3 (半模)
V_TOL = 0.30              # ±30%

MDOT_CONSISTENCY_LO = 0.5   # mdot / (u*rho*A) 比值下限
MDOT_CONSISTENCY_HI = 2.0

# 瓦斯继电器动作阈值 [m/s]，用于报告首页"离阈值多远"的换算。
# 0.8 是常见的油流继电器整定值；**以你这台继电器的铭牌/规程为准**，
# 不确定就按量级看，别把它当判决线写进论文。
RELAY_THRESHOLD = 0.8

# ---- 报告期望值 (SPEC §10 审计表) ----
EXPECTED_PEAK_HZ = 4.3    # 预期低频主峰
EXPECTED_BAND_HZ = (4.0, 5.0)
RIPPLE_HZ = 100.0         # 压力纹波

# ==========================================================================
# §7 结构侧
# ==========================================================================

# 节点定位：优先用 Named Selection；没有就按坐标窗选。
STRUCT_NAMED_SELECTIONS = {
    "top":    None,      # 例 "winding_top_disc"
    "bottom": None,
    "mid":    None,
}

# 坐标窗选备用（单位 m）：(xmin,xmax, ymin,ymax, zmin,zmax)
STRUCT_COORD_BOXES = {
    "top":    None,
    "bottom": None,
    "mid":    None,
}

# ==========================================================================
# 校验
# ==========================================================================

_REQUIRED_BEFORE_EXTRACT = ["MASS_SCALE", "SIGN_CONVENTION"]


def per_step_cas():
    """True = 每个时刻一对 cas+dat（动网格算例的典型存法）。"""
    return bool(CAS_TEMPLATE)


def case_path(n=None):
    """取 case 路径。

    per_step 模式且给了编号 -> 返回**该时刻的** cas；
    否则返回单一的 CASE_FILE。
    """
    if CAS_TEMPLATE and n is not None:
        return os.path.join(CASE_DIR, CAS_TEMPLATE.format(n=n))
    return os.path.join(CASE_DIR, CASE_FILE)


def dat_path(n):
    return os.path.join(CASE_DIR, DAT_TEMPLATE.format(n=n))


def smoke_indices(available):
    """SMOKE 要跑哪两个时刻。

    SMOKE_INDICES 显式给了就用它；给 None 就从实际可用编号里自动挑两个
    （中段 + 稍后，避开 t=0 的零流速初始场）。
    自动挑的意义：换算例后编号范围可能完全不同，写死的 [1,50] 会落空。
    """
    if SMOKE_INDICES:
        return list(SMOKE_INDICES)
    usable = [n for n in available if n > 0] or list(available)
    if not usable:
        return []
    if len(usable) == 1:
        return usable[:1]
    return [usable[len(usable) // 3], usable[2 * len(usable) // 3]]


def zone(logical):
    """按逻辑名取实际 zone 名，未配置即报错 (R4/R5)。"""
    name = ZONES.get(logical)
    if not name:
        raise KeyError(
            "config.ZONES 缺少 '%s' —— 请先跑 probe.jou，按 zones.txt 填写" % logical)
    return name


def assert_paths_ok():
    """路径守卫：防止拿着开发机的默认路径在新机器上瞎跑。

    §1 里那些默认值是开发机的路径，只在 discover 没跑过时兜底。
    到了新机器上如果它们还在生效，说明探路没做或没成功 —— 必须停下来说清楚，
    不能让 Fluent 去读一个根本不存在的目录然后报一堆看不懂的错 (SPEC R5)。
    """
    if not os.path.isdir(CASE_DIR):
        raise SystemExit(
            "STOP: 结果目录不存在:\n  %s\n\n"
            "多半是还没探路，或者 PROJECT_ROOT 填错了。\n"
            "当前 PROJECT_ROOT = %s\n\n"
            "先跑一次探路（几秒钟，不启动 Fluent）:\n"
            "    run_discover.bat\n"
            "路径不对就直接指定:\n"
            "    run_discover.bat --root \"D:\\你的\\项目路径\"\n"
            % (CASE_DIR, PROJECT_ROOT))


def assert_ready_for_extract():
    """extract/report 前的守卫：probe 结论没填就停 (SPEC R5)。"""
    missing = [k for k in _REQUIRED_BEFORE_EXTRACT if globals().get(k) is None]
    if missing:
        raise SystemExit(
            "STOP: config.py 中 %s 仍为 None。\n"
            "这些值必须由 probe 实测结论填入，禁止猜测 (SPEC R5/§4)。\n"
            "请先跑 probe.jou，读 ENVIRONMENT.md，填好后再运行。"
            % ", ".join(missing))


def ensure_dirs():
    for d in (WORK_DIR, OUTPUT_DIR, STRUCT_INPUT_DIR):
        os.makedirs(d, exist_ok=True)
