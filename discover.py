# -*- coding: utf-8 -*-
r"""
探路器 —— 纯文件系统扫描，不启动 Fluent，几秒钟出结果。

干三件事：
  1. 查这台机器：Fluent 装在哪、哪个版本、Python 和依赖齐不齐、磁盘够不够
  2. 查这个项目：cas/dat 在哪、叫什么、编号到几、有没有缺号、单个多大
  3. 判定**每步一个 cas** 还是**一个 cas 配 N 个 dat** —— 这决定 extract 的结构

产出：
  DISCOVERY.md            人看的报告
  work/discovered.json    config.py 自动读取的机器可读结果

全程只读，不写、不改、不动结果文件 (SPEC R1)。

    python discover.py
    python discover.py --root D:\path\to\your\case
"""

import argparse
import datetime
import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time

# --------------------------------------------------------------------------
# Fluent 结果文件的扩展名。顺序即优先级（.h5 是 CFF 新格式，.gz 是老格式）
# --------------------------------------------------------------------------
CAS_EXTS = [".cas.h5", ".cas.gz", ".cas"]
DAT_EXTS = [".dat.h5", ".dat.gz", ".dat"]

# 文件名里"最后一段数字"就是时间步编号
_NUM_RX = re.compile(r"^(?P<prefix>.*?)(?P<num>\d+)$")

# 扫描时跳过的目录（省时间，这些里面不会有结果文件）
SKIP_DIRS = {".git", "__pycache__", "node_modules", "GeometryCache",
             "svcache", ".svn"}

MAX_DEPTH = 8


# --------------------------------------------------------------------------
# 1. 机器状态
# --------------------------------------------------------------------------

def find_fluent():
    """找出这台机器上所有的 fluent.exe，按版本从新到旧排。"""
    cands = []

    # ANSYS 官方环境变量：AWP_ROOTxxx / ANSYSxxx_DIR
    for key, val in os.environ.items():
        m = re.match(r"^(?:AWP_ROOT|ANSYS)(\d{3})(?:_DIR)?$", key.upper())
        if not m or not val:
            continue
        base = val
        # ANSYSxxx_DIR 指向 <root>\ANSYS，要退一级
        if os.path.basename(base).upper() == "ANSYS":
            base = os.path.dirname(base)
        exe = os.path.join(base, "fluent", "ntbin", "win64", "fluent.exe")
        if os.path.exists(exe):
            cands.append((m.group(1), exe))

    # 常见安装根目录兜底
    roots = [r"C:\Program Files\ANSYS Inc", r"C:\Program Files\ANSYS",
             r"D:\Program Files\ANSYS Inc", r"D:\Program Files\ANSYS",
             r"E:\Program Files\ANSYS Inc", r"C:\ANSYS Inc", r"D:\ANSYS Inc"]
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for ent in entries:
            # v202 / v242 / 2024R2 ...
            m = re.match(r"^v(\d{3})$", ent, re.I)
            sub = os.path.join(root, ent)
            if m:
                exe = os.path.join(sub, "fluent", "ntbin", "win64", "fluent.exe")
                if os.path.exists(exe):
                    cands.append((m.group(1), exe))
                continue
            m = re.match(r"^(\d{4})R(\d)$", ent, re.I)
            if m and os.path.isdir(sub):
                for ent2 in os.listdir(sub):
                    if re.match(r"^v\d{3}$", ent2, re.I):
                        exe = os.path.join(sub, ent2, "fluent", "ntbin",
                                           "win64", "fluent.exe")
                        if os.path.exists(exe):
                            cands.append((ent2[1:], exe))

    # 去重，按版本号从新到旧
    seen, out = set(), []
    for ver, exe in cands:
        key = os.path.normcase(exe)
        if key in seen:
            continue
        seen.add(key)
        out.append({"version": ver, "exe": exe,
                    "label": "20%s R%s" % (ver[:2], ver[2])})
    out.sort(key=lambda d: d["version"], reverse=True)
    return out


def check_python():
    info = {"executable": sys.executable,
            "version": platform.python_version(),
            "packages": {}}
    for pkg in ("numpy", "matplotlib", "scipy", "ansys.dpf.core"):
        try:
            mod = __import__(pkg, fromlist=["__version__"])
            info["packages"][pkg] = getattr(mod, "__version__", "?")
        except Exception:
            info["packages"][pkg] = None
    return info


def check_disk(path):
    try:
        drive = os.path.splitdrive(os.path.abspath(path))[0] + os.sep
        u = shutil.disk_usage(drive)
        return {"drive": drive, "total_gb": round(u.total / 2**30, 1),
                "free_gb": round(u.free / 2**30, 1)}
    except OSError:
        return None


def check_locks_and_procs(root):
    """WB 残留 .lock 和正在跑的 ANSYS 进程 —— 会影响能不能读。"""
    locks = []
    for dirpath, dirnames, filenames in _walk(root):
        for fn in filenames:
            if fn.lower() == ".lock":
                locks.append(os.path.join(dirpath, fn))
    procs = []
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"],
                             capture_output=True, text=True, timeout=30)
        for line in out.stdout.splitlines():
            name = line.split(",")[0].strip('"') if "," in line else ""
            if re.match(r"^(fluent|AnsysWBU|RunWB2|MAPDL|ansys)", name, re.I):
                procs.append(name)
    except Exception:
        pass
    return locks, sorted(set(procs))


# --------------------------------------------------------------------------
# 2. 项目扫描
# --------------------------------------------------------------------------

def _walk(root):
    """限深遍历，跳过垃圾目录。"""
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath.count(os.sep) - base_depth >= MAX_DEPTH:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        yield dirpath, dirnames, filenames


def _split_ext(name):
    low = name.lower()
    for ext in CAS_EXTS:
        if low.endswith(ext):
            return name[:-len(ext)], ext, "cas"
    for ext in DAT_EXTS:
        if low.endswith(ext):
            return name[:-len(ext)], ext, "dat"
    return None, None, None


def scan_results(root):
    """扫出所有 cas/dat，按 (目录, 前缀, 扩展名, 数字宽度) 归组。"""
    groups = {}
    for dirpath, _dirnames, filenames in _walk(root):
        for fn in filenames:
            stem, ext, kind = _split_ext(fn)
            if not kind:
                continue
            m = _NUM_RX.match(stem)
            if m:
                prefix, num = m.group("prefix"), m.group("num")
                idx, width = int(num), len(num)
            else:
                prefix, idx, width = stem, None, 0

            key = (dirpath, prefix, ext, kind, width)
            g = groups.setdefault(key, {
                "dir": dirpath, "prefix": prefix, "ext": ext, "kind": kind,
                "width": width, "indices": [], "sizes": [], "unnumbered": []})
            try:
                size = os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                size = 0
            if idx is None:
                g["unnumbered"].append(fn)
            else:
                g["indices"].append(idx)
            g["sizes"].append(size)

    out = []
    for g in groups.values():
        g["indices"].sort()
        g["count"] = len(g["indices"]) + len(g["unnumbered"])
        g["size_total"] = sum(g["sizes"])
        g["size_mean"] = int(g["size_total"] / max(1, len(g["sizes"])))
        if g["indices"]:
            lo, hi = g["indices"][0], g["indices"][-1]
            have = set(g["indices"])
            g["gaps"] = [n for n in range(lo, hi + 1) if n not in have]
        else:
            g["gaps"] = []
        del g["sizes"]
        out.append(g)
    # 编号多的排前面
    out.sort(key=lambda d: (len(d["indices"]), d["count"]), reverse=True)
    return out


def _tmpl(g):
    """把一个组还原成 config 用的模板字符串。"""
    if g["width"]:
        return "%s{n:0%dd}%s" % (g["prefix"], g["width"], g["ext"])
    return g["prefix"] + g["ext"]


def _concrete_case_file(cas):
    """single 模式下 CASE_FILE 必须是**真实文件名**，不能是模板。

    带编号的 cas 组（哪怕只有一个编号）如果直接塞模板进去，
    config.CASE_FILE 就会变成字面量 "...{n:05d}.cas.gz"，读不到文件。
    """
    if cas["unnumbered"]:
        return cas["unnumbered"][0]
    if cas["indices"]:
        return _tmpl(cas).format(n=cas["indices"][0])
    return None


def decide_mode(groups):
    """判定 per-step cas 还是 single cas，并挑出要用的那一组。

    规则：找 indices 最多的 dat 组，再找与它**同目录、同前缀**的 cas 组。
      - cas 也有多个编号且与 dat 的编号高度重合  -> per_step（每步一对）
      - cas 只有一个（或没编号）                 -> single（一个 cas 配 N 个 dat）
    """
    dats = [g for g in groups if g["kind"] == "dat" and g["indices"]]
    if not dats:
        return {"mode": "none", "reason": "没扫到任何带编号的 dat 文件"}

    dat = dats[0]
    cas_same = [g for g in groups
                if g["kind"] == "cas" and g["dir"] == dat["dir"]
                and g["prefix"] == dat["prefix"]]
    # 前缀完全一致的优先；否则退而求其次，同目录里编号最多的 cas
    if not cas_same:
        cas_same = [g for g in groups
                    if g["kind"] == "cas" and g["dir"] == dat["dir"]]
        cas_same.sort(key=lambda d: len(d["indices"]), reverse=True)

    if not cas_same:
        return {"mode": "none", "dat": dat,
                "reason": "找到了 dat 但同目录下没有 cas"}

    cas = cas_same[0]
    d_idx, c_idx = set(dat["indices"]), set(cas["indices"])
    overlap = len(d_idx & c_idx)

    if len(c_idx) > 1 and overlap >= max(2, int(0.5 * len(d_idx))):
        mode, reason = "per_step", (
            "cas 有 %d 个编号、dat 有 %d 个，重合 %d 个 —— 每个时刻一对 cas+dat。"
            "动网格算例的典型存法：变形后的网格坐标存在每步的 cas 里。"
            % (len(c_idx), len(d_idx), overlap))
    else:
        mode, reason = "single", (
            "dat 有 %d 个编号，但 cas 只有 %d 个 —— 一个 cas 配多个 dat。"
            % (len(d_idx), len(c_idx)))

    # 探测用的时刻：优先取中段（避开 t=0 的初始场，那里流速恒为 0）
    usable = sorted(d_idx & c_idx) if mode == "per_step" else sorted(d_idx)
    nonzero = [n for n in usable if n > 0]
    probe_idx = nonzero[len(nonzero) // 2] if nonzero else (usable[0] if usable else None)

    return {"mode": mode, "reason": reason, "cas": cas, "dat": dat,
            "usable": usable, "probe_index": probe_idx, "overlap": overlap}


# --------------------------------------------------------------------------
# 2b. 从 cas 文件里直接读 zone 名（不启动 Fluent）
# --------------------------------------------------------------------------
# Fluent cas 里的 zone 声明是 ASCII 段：(39 (id type name)()) 或 (45 (...))
_ZONE_DECL = re.compile(rb"\((?:39|45) \((\d+) ([a-z0-9\-]+) ([^)\s]+)")

# 逻辑角色 <- zone 名的**末段**。
# 为什么取末段而不是整名做子串匹配：实际名字长这样
#   fluid_yzyg_fluid_yg    (油管)
#   fluid_yzyg_fluid__yz   (油枕)
# 两个名字里**都**含 "yz" 和 "yg"，整名子串匹配必然认错。
# 取最后一个 "fluid_" 之后的部分就干净了：yg / _yz -> yg / yz。
ROLE_BY_SUFFIX = {
    "dy": "winding_dy",     # 低压绕组
    "gy": "winding_gy",     # 高压绕组
    "yx": "tank",           # 油箱
    "yg": "pipe",           # 继电器油管
    "yz": "conservator",    # 油枕
}


def scan_zones_in_case(path, max_seconds=180):
    """流式解压 cas，抓出所有 zone 声明。只读，不落盘。

    实测：zone 声明躺在解压流的**最末尾**（一个 825 MB 的流里在 825.2 MB 处），
    所以必须整个走一遍，不能只读前面几十 MB。好在 gzip 解压很快 ——
    825 MB 实测 3.2 秒，相对于后面动辄几小时的提取完全可以忽略。

    .h5（CFF 新格式）是 HDF5 二进制，没法这样正则扫，直接返回空让上层降级。
    """
    if path.lower().endswith((".h5", ".cas.h5")):
        return [], "h5"
    opener = gzip.open if path.lower().endswith(".gz") else open

    zones, seen = [], set()
    t0 = time.time()
    tail = b""
    try:
        with opener(path, "rb") as f:
            while True:
                if time.time() - t0 > max_seconds:
                    return zones, "timeout"
                try:
                    chunk = f.read(8 << 20)
                except (EOFError, OSError):
                    break            # 截断/损坏：把已拿到的交出去
                if not chunk:
                    break
                buf = tail + chunk
                for m in _ZONE_DECL.finditer(buf):
                    key = m.group(0)
                    if key in seen:
                        continue
                    seen.add(key)
                    zones.append((int(m.group(1)),
                                  m.group(2).decode("latin-1", "replace"),
                                  m.group(3).decode("latin-1", "replace")))
                tail = buf[-4096:]
    except OSError as exc:
        return zones, "error: %s" % exc
    return zones, "ok"


def automap_zones(zones):
    """把实测到的 fluid cell zone 自动映射成五个逻辑角色。

    返回 (mapping, unresolved, cell_zones, ambiguous)。
    两条不猜的规矩 (SPEC R4/R5)：
      * 某个角色**一个候选都没有** -> 记进 unresolved；
      * 某个角色**有多个候选** -> 记进 ambiguous，**绝不取第一个了事**。
    第二条是加散热器这类改模型时的真实风险：新几何可能带来末段相同的
    新 zone（例如油箱被拆成两块、或散热器域的命名恰好撞上），
    早先的写法是"先到先得"且一声不吭，会静默选错 zone 而结果看着完全正常。
    """
    cells = [(zid, name) for zid, ztype, name in zones if ztype == "fluid"]
    cands = {}
    for zid, name in cells:
        low = name.lower()
        tail = low.rsplit("fluid_", 1)[-1] if "fluid_" in low else low.rsplit("_", 1)[-1]
        tail = tail.strip("_")
        role = ROLE_BY_SUFFIX.get(tail)
        if role:
            cands.setdefault(role, []).append(name)

    mapping = {r: v[0] for r, v in cands.items() if len(v) == 1}
    ambiguous = {r: v for r, v in cands.items() if len(v) > 1}
    unresolved = [r for r in ROLE_BY_SUFFIX.values() if r not in mapping]
    return mapping, unresolved, cells, ambiguous


# --------------------------------------------------------------------------
# 3. 报告
# --------------------------------------------------------------------------

def _mb(n):
    return "%.1f MB" % (n / 2**20) if n else "—"


def write_reports(root, fluents, py, disk, locks, procs, groups, verdict, here,
                  zmap=None, zunres=None, zcells=None, zstatus="skipped",
                  zamb=None):
    zmap = zmap or {}
    zunres = zunres or []
    zamb = zamb or {}
    zcells = zcells or []
    L = []
    A = L.append
    A("# DISCOVERY.md —— 探路结果（由 `python discover.py` 自动生成）")
    A("")
    A("生成时间: %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    A("")
    A("> 纯文件系统扫描，没有启动 Fluent，没有改动任何文件。")
    A("")

    # ---- 机器 ----
    A("## 1. 这台机器")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    A("| 主机 | `%s` (%s) |" % (platform.node(), platform.platform()))
    A("| Python | %s — `%s` |" % (py["version"], py["executable"]))
    for pkg, ver in py["packages"].items():
        A("| └ %s | %s |" % (pkg, ver if ver else "**未安装**"))
    if disk:
        A("| 磁盘 %s | 剩余 %s GB / 共 %s GB |"
          % (disk["drive"], disk["free_gb"], disk["total_gb"]))
    A("")

    A("### 找到的 Fluent")
    A("")
    if fluents:
        A("| 版本 | 路径 | 采用 |")
        A("|---|---|---|")
        for i, f in enumerate(fluents):
            A("| %s | `%s` | %s |"
              % (f["label"], f["exe"], "**是**" if i == 0 else ""))
        A("")
        A("默认采用最新版 **%s**。要换版本改 `config.py` 的 `FLUENT_EXE`。"
          % fluents[0]["label"])
    else:
        A("**没找到 fluent.exe** —— 请手工把路径填进 `config.py` 的 `FLUENT_EXE`。")
    A("")

    if procs:
        A("> **注意**：检测到正在运行的 ANSYS 进程 `%s`。" % ", ".join(procs))
        A("> 探测本身只读，不冲突；但别在长跑时跟它抢内存。")
        A("")
    if locks:
        A("> 检测到 %d 个残留 `.lock`（Workbench 被强杀会留下）。" % len(locks))
        A("> 本流水线用 Fluent 独立读 cas，**不受 .lock 影响**，无需处理：")
        for p in locks[:5]:
            A("> - `%s`" % p)
        A("")

    # ---- 项目 ----
    A("## 2. 项目扫描")
    A("")
    A("扫描根目录：`%s`" % root)
    A("")
    if not groups:
        A("**没扫到任何 cas/dat 文件。** 确认路径对不对，或者结果在别的盘。")
    else:
        A("| 目录 | 模板 | 类型 | 个数 | 编号范围 | 缺号 | 单个均值 |")
        A("|---|---|---|---|---|---|---|")
        for g in groups[:14]:
            rng = ("%d … %d" % (g["indices"][0], g["indices"][-1])
                   if g["indices"] else "（无编号）")
            gaps = ("无" if not g["gaps"]
                    else "%d 个" % len(g["gaps"]))
            d = g["dir"]
            if len(d) > 46:
                d = "…" + d[-45:]
            A("| `%s` | `%s` | %s | %d | %s | %s | %s |"
              % (d, _tmpl(g), g["kind"], g["count"], rng, gaps,
                 _mb(g["size_mean"])))
        if len(groups) > 14:
            A("")
            A("（还有 %d 组未列出）" % (len(groups) - 14))
    A("")

    # ---- 判定 ----
    A("## 3. 判定：每步一个 cas，还是一个 cas 配 N 个 dat")
    A("")
    mode = verdict.get("mode")
    if mode == "per_step":
        A("### → **per_step（每个时刻一对 cas+dat）**")
    elif mode == "single":
        A("### → **single（一个 cas + 多个 dat）**")
    else:
        A("### → **判不了**")
    A("")
    A(verdict.get("reason", ""))
    A("")

    if mode in ("per_step", "single"):
        cas, dat = verdict["cas"], verdict["dat"]
        A("| 项 | 值 |")
        A("|---|---|")
        A("| 结果目录 | `%s` |" % dat["dir"])
        A("| cas 模板 | `%s` |" % _tmpl(cas))
        A("| dat 模板 | `%s` |" % _tmpl(dat))
        A("| 可用时刻数 | %d |" % len(verdict["usable"]))
        A("| 探测用时刻 | **%s**（取中段，避开 t=0 的零流速初始场）"
          % verdict["probe_index"] + " |")
        A("| 单个 cas | %s |" % _mb(cas["size_mean"]))
        A("| 单个 dat | %s |" % _mb(dat["size_mean"]))
        A("")
        if mode == "per_step":
            est_lo = cas["size_mean"] / 2**20 / 200.0
            A("**耗时预估**：per_step 模式每一步都要重读 cas。")
            A("单个 cas %s，按本机实测的读取速度粗估每步 2~5 分钟，"
              % _mb(cas["size_mean"]))
            A("全量 %d 步约 **%.0f~%.0f 小时**，属于挂夜任务。"
              % (len(verdict["usable"]),
                 len(verdict["usable"]) * 2 / 60.0,
                 len(verdict["usable"]) * 5 / 60.0))
            A("走通单个时刻后会拿到准确的单步耗时，届时可以精确外推。")
            A("")
            A("> per_step 模式下 **Fluent 每读一次新 case 会清掉已建的 surface**，")
            A("> 所以监测面必须每步重建 —— `make_journal.py` 已按模式自动处理。")
        A("")

    # ---- zone 自动映射 ----
    A("## 3b. Zone 自动识别（直接从 cas 文件读，没启动 Fluent）")
    A("")
    if zstatus == "h5":
        A("cas 是 `.h5`（CFF 新格式，HDF5 二进制），没法用文本方式扫。")
        A("zone 名会在下一步 `run_probe.bat` 的 `list-zones` 里拿到。")
    elif zstatus == "skipped":
        A("没有可用的 cas，跳过。")
    elif not zcells:
        A("扫完了但没找到 fluid cell zone（状态: %s）。" % zstatus)
        A("zone 名会在下一步 `run_probe.bat` 的 `list-zones` 里拿到。")
    else:
        A("扫到 %d 个 fluid cell zone：" % len(zcells))
        A("")
        A("| id | zone 名 | 自动识别为 |")
        A("|---|---|---|")
        rev = {v: k for k, v in zmap.items()}
        role_cn = {"winding_dy": "低压绕组 winding_dy",
                   "winding_gy": "高压绕组 winding_gy",
                   "tank": "油箱 tank",
                   "pipe": "**继电器油管 pipe（监测截面在此）**",
                   "conservator": "油枕 conservator"}
        for zid, name in zcells:
            role = rev.get(name)
            A("| %d | `%s` | %s |"
              % (zid, name, role_cn.get(role, "—（没用上）") if role else "—（没用上）"))
        A("")
        if zamb:
            A("> ### 有角色对应到了**多个** zone —— 不替你猜")
            A(">")
            for role, names in sorted(zamb.items()):
                A("> - **%s**: %s" % (role, "、".join("`%s`" % n for n in names)))
            A(">")
            A("> 改了模型（比如加散热器）后新几何可能带来末段相同的 zone。")
            A("> 到底哪个才是要监测的那一个，只有你知道 —— 请照上表把")
            A("> `config.py` 的 `ZONES` 里这几个角色手工写死，再跑 `run_probe.bat`。")
            A("")
        if zunres:
            A("> **没认出来的角色：%s**" % ", ".join(zunres))
            A(">")
            A("> 自动识别是按 zone 名的**末段**匹配的"
              "（`fluid_yzyg_fluid_yg` -> `yg` -> 油管）。")
            A("> 这个算例的命名跟已知规律对不上，请照着上表把 `config.py` 的")
            A("> `ZONES` 手工填对，再跑 `run_probe.bat`。")
        else:
            A("> 五个角色全部自动识别成功，`config.py` 会直接采用，不用手填。")
            A("> 换工况时只要命名规律不变，这一步一样是自动的。")
    A("")

    A("## 4. config.py 会自动采用的值")
    A("")
    A("这些已写进 `work/discovered.json`，`config.py` 启动时自动读取，**你不用手改**：")
    A("")
    A("```python")
    if mode in ("per_step", "single"):
        A("CASE_DIR     = %r" % verdict["dat"]["dir"])
        A("CAS_TEMPLATE = %r" % (_tmpl(verdict["cas"]) if mode == "per_step" else None))
        A("CASE_FILE    = %r" % _concrete_case_file(verdict["cas"]))
        A("DAT_TEMPLATE = %r" % _tmpl(verdict["dat"]))
        A("PROBE_INDEX  = %r" % verdict["probe_index"])
    A("FLUENT_EXE   = %r" % (fluents[0]["exe"] if fluents else None))
    if zmap and not zunres and not zamb:
        A("ZONES = {")
        for role in ("winding_dy", "winding_gy", "tank", "pipe", "conservator"):
            A("    %-14r: %r," % (role, zmap[role]))
        A("}")
    A("```")
    A("")
    A("仍然需要**实测后人工确认**的三个物理判断（`MASS_SCALE` / `SIGN_CONVENTION` /")
    A("`SYMMETRY_PLANE`）由下一步的 `run_probe.bat` 产出，见 `ENVIRONMENT.md`。")
    A("")
    A("## 5. 下一步")
    A("")
    A("```")
    A("run_probe.bat")
    A("```")
    A("读一对 cas+dat（只读、不求解），产出 `ENVIRONMENT.md`，")
    A("核对三个锚点：监测面积 ≈ 0.0025263 m²、V_dy ≈ 0.02742 m³、V_gy ≈ 0.04932 m³。")

    md = os.path.join(here, "DISCOVERY.md")
    with open(md, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L))

    # ---- 机器可读 ----
    disc = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "host": platform.node(),
        "project_root": root,
        "fluent_exe": fluents[0]["exe"] if fluents else None,
        "fluent_all": fluents,
        "mode": mode,
        # 五个角色全认出来才写进去 —— 认不全就整份不给，让 config 退回默认值
        # 并由人照着 DISCOVERY.md 手工确认 (SPEC R4/R5)。
        "zones": zmap if (zmap and not zunres and not zamb) else None,
        "zones_unresolved": zunres,
        "zones_ambiguous": zamb,
        "zone_scan_status": zstatus,
        "cell_zones": [{"id": z, "name": n} for z, n in zcells],
    }
    if mode in ("per_step", "single"):
        cas, dat = verdict["cas"], verdict["dat"]
        disc.update({
            "case_dir": dat["dir"],
            "cas_template": _tmpl(cas) if mode == "per_step" else None,
            "case_file": _concrete_case_file(cas),
            "dat_template": _tmpl(dat),
            "probe_index": verdict["probe_index"],
            "usable_indices": verdict["usable"],
            "cas_size_mean": cas["size_mean"],
            "dat_size_mean": dat["size_mean"],
        })

    workdir = os.path.join(here, "work")
    os.makedirs(workdir, exist_ok=True)
    js = os.path.join(workdir, "discovered.json")
    with open(js, "w", encoding="utf-8") as f:
        json.dump(disc, f, indent=2, ensure_ascii=False)
    return md, js, disc


# --------------------------------------------------------------------------

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None, help="项目根目录（默认取 config.PROJECT_ROOT）")
    args = ap.parse_args()

    root = args.root
    if not root:
        sys.path.insert(0, here)
        try:
            import config as cfg
            root = cfg.PROJECT_ROOT
        except Exception:
            root = None
    if not root:
        raise SystemExit("STOP: 没给项目根目录。用 --root 指定，或填 config.PROJECT_ROOT。")

    print("扫描: %s" % root)
    if not os.path.isdir(root):
        print("\n!! 目录不存在: %s" % root)
        print("!! 用 --root 指定正确路径，或改 config.py 的 PROJECT_ROOT\n")

    fluents = find_fluent()
    py = check_python()
    disk = check_disk(root if os.path.isdir(root) else here)
    locks, procs = (check_locks_and_procs(root) if os.path.isdir(root)
                    else ([], []))
    groups = scan_results(root) if os.path.isdir(root) else []
    verdict = decide_mode(groups) if groups else {"mode": "none",
                                                  "reason": "目录不存在或没有结果文件"}

    # ---- 从 cas 里直接读 zone 名并自动映射（不启动 Fluent）----
    zmap, zunres, zcells, zstatus, zamb = {}, [], [], "skipped", {}
    if verdict.get("mode") in ("per_step", "single"):
        cas = verdict["cas"]
        idx = verdict.get("probe_index")
        if cas["unnumbered"]:
            cas_path = os.path.join(cas["dir"], cas["unnumbered"][0])
        elif idx is not None and idx in cas["indices"]:
            cas_path = os.path.join(cas["dir"], _tmpl(cas).format(n=idx))
        elif cas["indices"]:
            cas_path = os.path.join(cas["dir"], _tmpl(cas).format(n=cas["indices"][0]))
        else:
            cas_path = None
        if cas_path and os.path.exists(cas_path):
            print("读 zone 名: %s" % os.path.basename(cas_path))
            print("  (zone 声明在解压流末尾，要整个走一遍；几秒到几十秒)")
            t0 = time.time()
            zones, zstatus = scan_zones_in_case(cas_path)
            zmap, zunres, zcells, zamb = automap_zones(zones)
            print("  %.1f 秒，%d 个 zone 声明，%d 个 fluid cell zone"
                  % (time.time() - t0, len(zones), len(zcells)))

    md, js, disc = write_reports(root, fluents, py, disk, locks, procs,
                                 groups, verdict, here,
                                 zmap, zunres, zcells, zstatus, zamb)

    # ---- 控制台摘要 ----
    print("")
    print("Fluent   : %s" % (fluents[0]["label"] + "  " + fluents[0]["exe"]
                             if fluents else "!! 没找到"))
    miss = [p for p, v in py["packages"].items()
            if v is None and p in ("numpy", "matplotlib")]
    print("Python   : %s  %s" % (py["version"],
                                 "缺少 " + ", ".join(miss) if miss else "依赖齐全"))
    print("结果文件 : %d 组" % len(groups))
    print("判定     : %s" % disc.get("mode"))
    if disc.get("mode") in ("per_step", "single"):
        print("           cas 模板 %s" % disc.get("cas_template"))
        print("           dat 模板 %s" % disc.get("dat_template"))
        print("           可用时刻 %d 个，探测用 %s"
              % (len(disc.get("usable_indices", [])), disc.get("probe_index")))
    print("")
    print("报告     : %s" % md)
    print("配置     : %s" % js)
    print("")
    print("下一步   : run_probe.bat")


if __name__ == "__main__":
    main()
