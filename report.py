# -*- coding: utf-8 -*-
"""
读 Fluent 原始报告 txt -> results.csv -> 图 -> 审计 -> 单文件 HTML (SPEC §8/§10)。

    python report.py                # 用 work/manifest.json 指定的 raw 目录
    python report.py --raw <dir>    # 指定别的 raw 目录

红线相关：
  R2  管道流速一律用带符号的**穿面**速度分量（跟随 MONITOR_AXIS），且乘 SIGN_CONVENTION 归一到"朝油枕为正"。
      本文件里不存在 velocity-magnitude 作为流速指标的代码路径。
  R3  Q(t) 只从 d(V_dy+V_gy)/dt 得到，绝不从耦合壁面 flux 取。
  R5  SMOKE 模式下任一断言 FAIL -> 出报告后以非零码退出，阻止带病跑全量。
"""

import argparse
import base64
import csv
import datetime
import io
import json
import math
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import config as cfg

# --------------------------------------------------------------------------
# 字体：有中文字体就用中文标签，没有就退回英文，绝不出豆腐块
# --------------------------------------------------------------------------

def setup_fonts():
    from matplotlib import font_manager
    have = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "SimSun"):
        if name in have:
            matplotlib.rcParams["font.family"] = ["sans-serif"]
            matplotlib.rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
            matplotlib.rcParams["axes.unicode_minus"] = False
            return True
    matplotlib.rcParams["axes.unicode_minus"] = False
    return False


CJK = setup_fonts()


def L(zh, en):
    """标签二选一。"""
    return zh if CJK else en


# --------------------------------------------------------------------------
# 容错解析器 (SPEC §6) —— 实现在 fluent_parse.py，两个脚本共用一份
# --------------------------------------------------------------------------

from fluent_parse import parse_report, parse_flowtimes    # noqa: E402


# --------------------------------------------------------------------------
# 装配 results.csv
# --------------------------------------------------------------------------

COLUMNS = ["t_ms", "u_avg_signed", "mdot_half", "mdot_full", "p_avg",
           "V_dy", "V_gy", "V_sum", "vmax_yx", "net_flux_all_bc"]

UNITS = {
    "t_ms": "ms", "u_avg_signed": "m/s", "mdot_half": "kg/s",
    "mdot_full": "kg/s", "p_avg": "Pa", "V_dy": "m^3", "V_gy": "m^3",
    "V_sum": "m^3", "vmax_yx": "m/s", "net_flux_all_bc": "kg/s",
}


def load_manifest(raw_override=None):
    path = os.path.join(cfg.WORK_DIR, "manifest.json")
    if not os.path.exists(path):
        raise SystemExit(
            "STOP: 找不到 %s\n先跑 make_journal.py extract（或 make_fake_data.py）。" % path)
    with open(path, "r", encoding="utf-8") as f:
        man = json.load(f)
    if raw_override:
        man["raw_dir"] = raw_override
    return man


def collect(man, log):
    raw = man["raw_dir"]
    dt = man.get("dt", cfg.DT)
    ft = parse_flowtimes(os.path.join(cfg.WORK_DIR, "extract_transcript.txt"))

    rows, missing = [], []
    consec = 0                      # 连续失败计数 (SPEC §6)
    for n in man["indices"]:
        vals = {}
        ok = True
        for q in man["quantities"]:
            p = os.path.join(raw, "%s_%05d.txt" % (q, n))
            v = parse_report(p)
            if v is None:
                ok = False
                log.append("step %05d: 缺失或解析失败 -> %s" % (n, os.path.basename(p)))
            vals[q] = v
        if not ok:
            missing.append(n)
            consec += 1
            # SPEC §6：单个失败跳过继续，连续 MAX_CONSEC_FAIL 个失败即中止。
            # 中止点放在解析侧而不是 journal 侧 —— Fluent journal 没有条件分支，
            # 做不到"跑到一半自己停"；解析侧发现连续失败就停下并报告，
            # 效果一样（阻止带着大面积缺数据的结果继续出图出结论），且能给出明确原因。
            if consec >= cfg.MAX_CONSEC_FAIL:
                raise SystemExit(
                    "STOP: 连续 %d 个时刻解析失败（%s），已中止 (SPEC §6)。\n"
                    "多半是 Fluent 那边从某一步起整体错位了 —— "
                    "去 work/extract_run.log 里找最后一个 ###STEP-xxxxx-DONE### 哨兵，\n"
                    "错位就发生在它之后。常见原因见 HOWTO.md「常见错」。"
                    % (consec, missing[-consec:]))
            continue
        consec = 0

        t_s = n * dt
        if n in ft:
            # 时间轴交叉核对：文件名推的 t 与 dat 内部 flow-time 差太多就记一笔
            if abs(ft[n] - t_s) > max(1e-9, 0.51 * dt):
                log.append("step %05d: 文件名推 t=%.6g s 与内部 flow-time=%.6g s 不一致"
                           % (n, t_s, ft[n]))
            t_s = ft[n]

        sign = cfg.SIGN_CONVENTION
        u = sign * vals["u"]
        mdot_half = sign * vals["mdot"]
        rows.append({
            "n": n,
            "t_ms": t_s * 1000.0,
            "u_avg_signed": u,
            "mdot_half": mdot_half,
            "mdot_full": mdot_half * cfg.MASS_SCALE,
            "p_avg": vals["p"],
            "V_dy": vals["vdy"],
            "V_gy": vals["vgy"],
            "V_sum": vals["vdy"] + vals["vgy"],
            "vmax_yx": vals["vmax"],
            "net_flux_all_bc": vals["flux"],
        })
    return rows, missing


def collect_areas(man):
    """per_step 模式下每步都量了监测面面积，收回来做稳定性审计。

    网格在动，如果某一步 x=-1.2 不再干净地切到管子里（比如切到了别的域，
    或者面根本没建出来），面积会立刻变样。不逐步量就会拿着废掉的面继续
    报数据，而且报得很安静 —— 这是 SPEC §3.4 截面污染在动网格下的翻版。
    """
    if not man.get("area_per_step"):
        return {}
    raw = man["raw_dir"]
    out = {}
    for n in man["indices"]:
        v = parse_report(os.path.join(raw, "area_%05d.txt" % n))
        if v is not None:
            out[n] = v
    return out


def audit_area_stability(audit, areas):
    if len(areas) < 2:
        return
    vals = np.array(list(areas.values()), float)
    mean = float(vals.mean())
    spread = (float(vals.max()) - float(vals.min())) / mean if mean else float("inf")
    worst_n = max(areas, key=lambda k: abs(areas[k] - mean))
    audit.add("监测面面积逐步波动", "%.3g %%" % (spread * 100),
              "PASS" if spread < 0.05 else "WARN",
              "%d 步全部实测；均值 %.6g m²，偏离最大的是第 %d 步 (%.6g)。"
              "动网格下面积应基本不变；波动大说明某些时刻截面切歪了 (SPEC §3.4)"
              % (len(areas), mean, worst_n, areas[worst_n]))


def write_csv(rows, outdir):
    path = os.path.join(outdir, "results.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("# 单位: " + ", ".join("%s[%s]" % (c, UNITS[c]) for c in COLUMNS) + "\n")
        f.write("# u_avg_signed / mdot_* 已乘 SIGN_CONVENTION=%s，正=朝油枕 (SPEC R2)\n"
                % cfg.SIGN_CONVENTION)
        f.write("# mdot_full = mdot_half x MASS_SCALE=%s (SPEC §3.3)\n" % cfg.MASS_SCALE)
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: "%.10g" % r[c] for c in COLUMNS})
    return path


# --------------------------------------------------------------------------
# 派生量
# --------------------------------------------------------------------------

def central_diff(t, y):
    """中心差分，端点用单边 (SPEC §3.2)。t 单位 s。"""
    t = np.asarray(t, float)
    y = np.asarray(y, float)
    n = len(t)
    d = np.full(n, np.nan)
    if n < 2:
        return d
    d[0] = (y[1] - y[0]) / (t[1] - t[0])
    d[-1] = (y[-1] - y[-2]) / (t[-1] - t[-2])
    if n > 2:
        d[1:-1] = (y[2:] - y[:-2]) / (t[2:] - t[:-2])
    return d


def fft_spectrum(t_s, y):
    """Hann 窗单边幅度谱。返回 (freq, amp, df)。"""
    y = np.asarray(y, float)
    n = len(y)
    if n < 8:
        return None, None, None
    y = y - y.mean()
    win = np.hanning(n)
    yw = y * win
    dt = float(np.mean(np.diff(t_s)))
    spec = np.fft.rfft(yw)
    freq = np.fft.rfftfreq(n, dt)
    # 补偿窗口相干增益
    amp = np.abs(spec) * 2.0 / (np.sum(win))
    return freq, amp, 1.0 / (n * dt)


def peak_in_band(freq, amp, lo, hi):
    if freq is None:
        return None, None
    m = (freq >= lo) & (freq <= hi)
    if not m.any():
        return None, None
    i = np.argmax(amp[m])
    return float(freq[m][i]), float(amp[m][i])


def estimate_freq_zerocross(t_s, y, smooth_hz=None):
    """短记录下的时域频率估计：低通后数过零点。

    记录长度不足以让 FFT 分辨主峰时（Δf > 主峰频率），FFT 会给出误导性的
    "无峰"。这里退回时域：先用滑动平均滤掉高频纹波，再用过零间隔估周期。
    返回 (freq_Hz, n_crossings)；估不出来返回 (None, 0)。
    """
    y = np.asarray(y, float)
    t_s = np.asarray(t_s, float)
    n = len(y)
    if n < 5:
        return None, 0

    dt = float(np.mean(np.diff(t_s)))
    if smooth_hz:
        win = max(3, int(round(1.0 / (smooth_hz * dt))))
        if win < n:
            kern = np.ones(win) / win
            y = np.convolve(y, kern, mode="same")
            # 卷积端点不可信，掐掉
            half = win // 2
            y = y[half:n - half] if n - 2 * half >= 5 else y
            t_s = t_s[half:n - half] if len(t_s) - 2 * half >= 5 else t_s

    y = y - np.mean(y)
    sign = np.sign(y)
    idx = np.where(np.diff(sign) != 0)[0]
    if len(idx) < 2:
        return None, len(idx)

    # 线性插值定位过零时刻
    zeros = []
    for i in idx:
        y0, y1 = y[i], y[i + 1]
        if y1 == y0:
            continue
        frac = -y0 / (y1 - y0)
        zeros.append(t_s[i] + frac * (t_s[i + 1] - t_s[i]))
    if len(zeros) < 2:
        return None, len(zeros)

    half_periods = np.diff(zeros)
    period = 2.0 * float(np.median(half_periods))
    if period <= 0:
        return None, len(zeros)
    return 1.0 / period, len(zeros)


# --------------------------------------------------------------------------
# 审计
# --------------------------------------------------------------------------

class Audit(object):
    """审计表。

    两类条目要分清楚，否则会把"数据集固有限制"误当成"流水线有病"：
      blocking=True  —— SPEC §7 的 SMOKE 断言，任一 FAIL 即停，禁止跑全量。
      blocking=False —— SPEC §10 的审计项，只报告不拦路（用 WARN 提醒）。
    """

    def __init__(self):
        self.items = []

    def add(self, name, value, verdict, note="", blocking=False):
        self.items.append(dict(name=name, value=value, verdict=verdict,
                               note=note, blocking=blocking))

    def failed(self):
        """只有 blocking 的 FAIL 才拦路。"""
        return [i for i in self.items if i["verdict"] == "FAIL" and i["blocking"]]

    def warnings(self):
        return [i for i in self.items
                if i["verdict"] in ("WARN", "FAIL") and not i["blocking"]]


def within(x, target, tol):
    return abs(x - target) <= abs(target) * tol


def smoke_assertions(audit_obj, rows, area):
    """SPEC §7：C 级 SMOKE 断言 —— 全部 blocking，任一 FAIL 即停。"""

    class _B(object):
        def add(self, *a, **k):
            k["blocking"] = True
            audit_obj.add(*a, **k)

    audit = _B()

    # 1 监测面面积
    if area is None:
        audit.add("监测面面积", "—", "FAIL", "extract_area.txt 缺失或解析失败")
    else:
        half_ok = within(area, cfg.AREA_HALF, cfg.AREA_TOL)
        full_ok = within(area, cfg.AREA_FULL, cfg.AREA_TOL)
        if half_ok or full_ok:
            kind = "半截面(对称面切半)" if half_ok else "整截面"
            implied = 2.0 if half_ok else 1.0
            v = "FAIL" if abs(implied - cfg.MASS_SCALE) > 1e-9 else "PASS"
            note = "判定=%s -> 应有 MASS_SCALE=%.1f，config 里是 %s" % (
                kind, implied, cfg.MASS_SCALE)
            audit.add("监测面面积 [m²]", "%.6g" % area, v, note)
        else:
            dev = min(abs(area / cfg.AREA_HALF - 1), abs(area / cfg.AREA_FULL - 1))
            audit.add("监测面面积 [m²]", "%.6g" % area, "FAIL",
                      "既不匹配 %.4g 也不匹配 %.4g（偏差 %.1f%%）；"
                      "疑似截到别的域 (SPEC §3.4)"
                      % (cfg.AREA_HALF, cfg.AREA_FULL, dev * 100))

    if not rows:
        audit.add("数据行数", "0", "FAIL", "没有成功解析的时刻")
        return

    u = np.array([r["u_avg_signed"] for r in rows])
    # 2 面平均 x-velocity 量级
    umax = float(np.max(np.abs(u)))
    if cfg.U_ABS_MIN <= umax <= cfg.U_ABS_MAX:
        audit.add("max|面平均 %s-velocity| [m/s]" % cfg.MONITOR_AXIS, "%.6g" % umax, "PASS",
                  "落在 [%g, %g]" % (cfg.U_ABS_MIN, cfg.U_ABS_MAX))
    else:
        audit.add("max|面平均 %s-velocity| [m/s]" % cfg.MONITOR_AXIS, "%.6g" % umax, "FAIL",
                  "超出 [%g, %g]" % (cfg.U_ABS_MIN, cfg.U_ABS_MAX))

    # 3 绕组体积
    for key, nominal in (("V_dy", cfg.V_DY_NOMINAL), ("V_gy", cfg.V_GY_NOMINAL)):
        vals = np.array([r[key] for r in rows])
        v = float(np.mean(vals))
        ok = within(v, nominal, cfg.V_TOL)
        audit.add("%s 均值 [m³]" % key, "%.6g" % v, "PASS" if ok else "FAIL",
                  "预期 %.4g ±%d%%" % (nominal, cfg.V_TOL * 100))

    # 4 质量流量与 u*rho*A 一致性
    if area:
        ratios = []
        for r in rows:
            denom = r["u_avg_signed"] * cfg.RHO_REF * area
            if abs(denom) > 1e-12:
                ratios.append(r["mdot_half"] / denom)
        if ratios:
            med = float(np.median(ratios))
            ok = cfg.MDOT_CONSISTENCY_LO <= med <= cfg.MDOT_CONSISTENCY_HI
            audit.add("mdot / (u·ρ·A) 中位数", "%.4g" % med,
                      "PASS" if ok else "FAIL",
                      "预期 %g~%g" % (cfg.MDOT_CONSISTENCY_LO, cfg.MDOT_CONSISTENCY_HI))
        else:
            audit.add("mdot / (u·ρ·A) 中位数", "—", "INFO", "u 全为 0，无法比值")


def physics_audit(audit, rows, area):
    """SPEC §10 审计表。"""
    if len(rows) < 2:
        audit.add("时程审计", "—", "INFO", "时刻数 <2，无法做时程/频谱审计")
        return {}

    t_ms = np.array([r["t_ms"] for r in rows])
    t_s = t_ms / 1000.0
    u = np.array([r["u_avg_signed"] for r in rows])
    p = np.array([r["p_avg"] for r in rows])
    vsum = np.array([r["V_sum"] for r in rows])
    vmax = np.array([r["vmax_yx"] for r in rows])
    mdot_full = np.array([r["mdot_full"] for r in rows])
    flux = np.array([r["net_flux_all_bc"] for r in rows])

    # 峰值
    iu = int(np.argmax(np.abs(u)))
    audit.add("流速峰值 [m/s] @ 时刻", "%.6g @ %.4g ms" % (u[iu], t_ms[iu]), "INFO")
    ip = int(np.argmax(np.abs(p - p.mean())))
    audit.add("压力峰值(去均值) [Pa] @ 时刻",
              "%.6g @ %.4g ms" % (p[ip] - p.mean(), t_ms[ip]), "INFO")

    # 峰间相位差 vs T/4
    freq_u, amp_u, df = fft_spectrum(t_s, u)
    f_peak, _ = peak_in_band(freq_u, amp_u, *cfg.EXPECTED_BAND_HZ)
    d = {"f_peak": f_peak, "df": df}

    # --- 频率分辨率是否够得着期望主峰 ---
    T_rec = float(t_s[-1] - t_s[0])
    f_used, f_src = None, None

    if df is not None and df >= cfg.EXPECTED_PEAK_HZ:
        # 记录长度根本不足以分辨主峰：必须说清楚，不能只说"无峰"
        need_T = 3.0 / cfg.EXPECTED_PEAK_HZ
        audit.add("FFT 频率分辨率 Δf [Hz]", "%.4g" % df, "WARN",
                  "记录长度 T=%.4g s -> Δf=%.3g Hz ≥ 期望主峰 %.1f Hz，"
                  "FFT 在原理上分辨不出该峰（第一个非零频点就是 %.3g Hz）。"
                  "要分辨需 T ≳ %.2f s，即约 %d 个 dat。"
                  "这是数据集长度的固有限制，不是流水线故障 —— 不拦路，但"
                  "论文里不能拿这段 FFT 说 4~5 Hz 主峰。"
                  % (T_rec, df, cfg.EXPECTED_PEAK_HZ, df, need_T,
                     int(math.ceil(need_T / cfg.DT))))
        f_zc, ncross = estimate_freq_zerocross(t_s, u, smooth_hz=cfg.RIPPLE_HZ)
        # 过零点 < 3 只有一个半周期，配合包络衰减完全不可靠，不能拿来对 T/4
        if f_zc and ncross >= 3:
            f_used, f_src = f_zc, "时域过零估计"
            okz = cfg.EXPECTED_BAND_HZ[0] <= f_zc <= cfg.EXPECTED_BAND_HZ[1]
            audit.add("主频（时域过零估计）[Hz]", "%.4g" % f_zc,
                      "PASS" if okz else "WARN",
                      "FFT 不可用时的替代估计，基于 %d 个过零点；预期 %g~%g Hz。"
                      "仅供量级判断，不能当频谱结论。"
                      % (ncross, cfg.EXPECTED_BAND_HZ[0], cfg.EXPECTED_BAND_HZ[1]))
        elif f_zc:
            audit.add("主频（时域过零估计）[Hz]", "%.4g" % f_zc, "WARN",
                      "只有 %d 个过零点（不足 1 个完整周期），叠加包络衰减后"
                      "该估计不可靠，已不用于 T/4 相位对照。" % ncross)
        else:
            audit.add("主频（时域过零估计）[Hz]", "—", "WARN",
                      "记录内过零点不足（%d 个），连半个周期都不到，无法估计主频。"
                      % ncross)
    elif f_peak:
        f_used, f_src = f_peak, "FFT"
        okf = cfg.EXPECTED_BAND_HZ[0] <= f_peak <= cfg.EXPECTED_BAND_HZ[1]
        audit.add("FFT 主峰频率 [Hz]", "%.4g" % f_peak, "PASS" if okf else "WARN",
                  "预期 %g~%g Hz（目标 %.1f）；Δf=%.4g Hz，T=%.4g s"
                  % (cfg.EXPECTED_BAND_HZ[0], cfg.EXPECTED_BAND_HZ[1],
                     cfg.EXPECTED_PEAK_HZ, df, T_rec))
    else:
        audit.add("FFT 主峰频率 [Hz]", "—", "WARN",
                  "Δf=%.3g Hz 够用但 %g~%g Hz 频带内没有峰"
                  % (df or float("nan"), *cfg.EXPECTED_BAND_HZ))

    d["f_used"], d["f_src"] = f_used, f_src

    # 峰间相位差 vs T/4
    if f_used:
        quarter_ms = 1000.0 / (4.0 * f_used)
        dphi_ms = abs(t_ms[iu] - t_ms[ip])
        ok = abs(dphi_ms - quarter_ms) <= 0.5 * quarter_ms
        audit.add("流速/压力 峰间相位差 [ms]", "%.4g" % dphi_ms,
                  "PASS" if ok else "INFO",
                  "T/4 预期 %.4g ms (f=%.3g Hz, 来源: %s)"
                  % (quarter_ms, f_used, f_src))
    else:
        audit.add("流速/压力 峰间相位差 [ms]", "%.4g" % abs(t_ms[iu] - t_ms[ip]),
                  "INFO", "无可用主频，无法与 T/4 对照")

    # 100 Hz 占比（压力）
    freq_p, amp_p, _ = fft_spectrum(t_s, p)
    if freq_p is not None:
        f100, a100 = peak_in_band(freq_p, amp_p, cfg.RIPPLE_HZ * 0.8, cfg.RIPPLE_HZ * 1.2)
        amax = float(np.max(amp_p)) if len(amp_p) else 0.0
        if f100 and amax > 0:
            audit.add("压力 100 Hz 纹波占比", "%.3g %%" % (100.0 * a100 / amax), "INFO",
                      "峰在 %.4g Hz" % f100)
    d["freq_u"], d["amp_u"] = freq_u, amp_u
    d["freq_p"], d["amp_p"] = freq_p, amp_p

    # 核心审计：Q(t) vs 管道体积流量 (SPEC R3 / §10 图3)
    dVdt = central_diff(t_s, vsum)
    q_wind = cfg.MASS_SCALE * dVdt          # 折算全模
    q_pipe = mdot_full / cfg.RHO_REF
    d["q_wind"], d["q_pipe"] = q_wind, q_pipe
    d["t_ms"] = t_ms

    denom = np.max(np.abs(q_pipe))
    if denom > 0:
        scale_ratio = np.max(np.abs(q_wind)) / denom
        ok = 0.5 <= scale_ratio <= 2.0
        audit.add("Q(t) / 管道体积流量 (峰值比)", "%.4g" % scale_ratio,
                  "PASS" if ok else "INFO",
                  "Q(t)=MASS_SCALE·d(V_dy+V_gy)/dt (SPEC R3)；不设硬门限，记录供审计")
        resid = q_wind - q_pipe
        good = np.isfinite(resid)
        audit.add("Q(t) 残差 RMS / 管流量峰值",
                  "%.3g %%" % (100.0 * np.sqrt(np.mean(resid[good] ** 2)) / denom),
                  "INFO")
    else:
        audit.add("Q(t) / 管道体积流量", "—", "INFO", "管流量恒为 0")

    # 净通量残差
    ref = max(np.max(np.abs(mdot_full)), 1e-30)
    rel = np.max(np.abs(flux)) / ref
    audit.add("净通量残差 max|net| [kg/s]", "%.3g" % float(np.max(np.abs(flux))),
              "PASS" if rel < 0.05 else "INFO",
              "相对管道质量流量峰值 %.3g %%（守恒审计，非 scaled continuity, SPEC §3.5）"
              % (rel * 100))

    # 伪速度衰减
    if len(vmax):
        pk = float(np.max(vmax))
        end = float(vmax[-1])
        ratio = end / pk if pk > 0 else float("nan")
        audit.add("伪速度 末值/峰值", "%.3g" % ratio,
                  "PASS" if ratio < 0.5 else "INFO",
                  "fluid_yx 畸变单元伪速度应随时间衰减 (SPEC §3.6)；峰 %.3g m/s" % pk)
    return d


# --------------------------------------------------------------------------
# 结构侧 (SPEC §9)
# --------------------------------------------------------------------------

SYNTHETIC_MARK = "# SYNTHETIC-DEMO-DATA"


def load_structure(log, is_fake_run=False):
    """优先 ansys-dpf-core 读 rst，装不上/没有就降级读 structure_input/*.csv。

    is_fake_run=False 时会**拒绝**带合成标记的文件：那是 make_fake_data.py 造的
    演示数据，跟真实结构 CSV 同目录同列名，混进来就会让图 4 画出一条与本算例
    毫无关系的曲线，而且只在日志里留一行不起眼的记录。宁可不画，也不能画错。
    """
    if cfg.RST_FILE and os.path.exists(cfg.RST_FILE):
        try:
            import ansys.dpf.core  # noqa: F401
            log.append("结构侧: 检测到 ansys-dpf-core 与 rst，但本流水线的 dpf "
                       "抽取需在结果机按 Named Selection 配置后启用（见 HOWTO）。")
        except ImportError:
            log.append("结构侧: 未安装 ansys-dpf-core，降级到 CSV 接口。")

    if not os.path.isdir(cfg.STRUCT_INPUT_DIR):
        return None
    cands = [f for f in os.listdir(cfg.STRUCT_INPUT_DIR) if f.lower().endswith(".csv")]
    if not cands:
        log.append("结构侧: structure_input/ 下没有 CSV，跳过结构图 (SPEC §9 降级接口)。")
        return None

    path = os.path.join(cfg.STRUCT_INPUT_DIR, sorted(cands)[0])

    # 合成数据闸门
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            head = f.readline()
    except OSError:
        head = ""
    if SYNTHETIC_MARK in head and not is_fake_run:
        log.append("结构侧: **拒绝使用** %s —— 该文件带合成数据标记 "
                   "(%s)，是 make_fake_data.py 造的演示数据，不是真实结构结果。"
                   "图 4 已跳过。要画真实结构图，请把 Mechanical 导出的 CSV "
                   "放进 structure_input/ 并删掉这个合成文件。"
                   % (os.path.basename(path), SYNTHETIC_MARK))
        return None

    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            # 跳过以 # 开头的注释行，再交给 DictReader
            lines = [ln for ln in f if not ln.lstrip().startswith("#")]
        import io as _io
        with _io.StringIO("".join(lines)) as f:
            rd = csv.DictReader(f)
            data = {k: [] for k in rd.fieldnames}
            for row in rd:
                for k, v in row.items():
                    try:
                        data[k].append(float(v))
                    except (TypeError, ValueError):
                        data[k].append(float("nan"))
    except OSError as exc:
        log.append("结构侧: 读 %s 失败 (%s)" % (path, exc))
        return None
    log.append("结构侧: 使用降级接口 %s" % path)
    return {k: np.array(v) for k, v in data.items()}


# --------------------------------------------------------------------------
# 图 (SPEC §10)
# --------------------------------------------------------------------------

FIGS = []
SKIPPED = []      # (name, title, 原因) —— 画不出来的图必须说明白，不能静默消失


def _mk(n):
    """点少时加数据点标记。

    matplotlib 纯画线模式下，单个点**一个像素都不显示** —— 单时刻走通链路时
    整张图看着是空的，用户以为图坏了（实际发生过）。点数少于 30 就把点画出来。
    """
    return dict(marker="o", markersize=4) if n <= 30 else {}


def _skip(name, title, why):
    """记录一张没画成的图。

    静默少一张图是最坏的交付方式：用户只会看到"有几张图没有"，
    既不知道是数据不够还是程序炸了，也不知道该怎么办。
    """
    SKIPPED.append((name, title, why))


def _save(fig, name, title):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=300, bbox_inches="tight")
    plt.close(fig)
    FIGS.append((name, title, base64.b64encode(buf.getvalue()).decode("ascii")))


def _stamp(ax, case_tag):
    ax.set_title(ax.get_title() + "\n%s | %s" % (case_tag, datetime.date.today()),
                 fontsize=9)


def fig_velocity(rows, case_tag):
    t = [r["t_ms"] for r in rows]
    u = [r["u_avg_signed"] for r in rows]
    m = [r["mdot_full"] for r in rows]

    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(t, u, lw=1.4, color="#1f77b4", **_mk(len(t)), label=L("面平均 %s-velocity (带符号)" % cfg.MONITOR_AXIS,
                                                   "area-avg %s-velocity (signed)" % cfg.MONITOR_AXIS))
    ax.axhline(0, color="0.6", lw=0.8)
    ax.set_xlabel(L("时间 [ms]", "time [ms]"))
    ax.set_ylabel(L("管道流速 [m/s]", "pipe velocity [m/s]"), color="#1f77b4")
    ax.tick_params(axis="y", labelcolor="#1f77b4")

    ax2 = ax.twinx()
    ax2.plot(t, m, lw=1.0, ls="--", color="#d62728", **_mk(len(t)),
             label=L("质量流量 (全模)", "mass flow (full model)"))
    ax2.set_ylabel(L("质量流量 [kg/s]", "mass flow [kg/s]"), color="#d62728")
    ax2.tick_params(axis="y", labelcolor="#d62728")

    ax.set_title(L("图1 带符号管道流速 + 全模质量流量",
                   "Fig.1 signed pipe velocity + full-model mass flow"))
    _stamp(ax, case_tag)
    ax.text(0.01, 0.02,
            L("符号约定: 正 = 朝油枕 (SIGN_CONVENTION=%s)；禁用 velocity-magnitude"
              % cfg.SIGN_CONVENTION,
              "sign: + = toward conservator (SIGN_CONVENTION=%s)" % cfg.SIGN_CONVENTION),
            transform=ax.transAxes, fontsize=8, color="0.3")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=8, loc="upper right")
    ax.grid(alpha=0.3)
    _save(fig, "fig1_velocity", L("图1 流速时程", "Fig.1 velocity history"))


def fig_fft(d, case_tag):
    if d.get("freq_u") is None:
        _skip("fig2_fft", L("图2 流速与压力频谱", "Fig.2 spectra"),
              "时刻数不足（做 FFT 至少要 8 个时刻）。"
              "跑 SMOKE 或全量后就有了。")
        return
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    for ax, (f, a, lab, col) in zip(axes, [
            (d["freq_u"], d["amp_u"], L("流速", "velocity"), "#1f77b4"),
            (d["freq_p"], d["amp_p"], L("压力", "pressure"), "#d62728")]):
        if f is None:
            continue
        ax.plot(f, a, lw=1.1, color=col)
        ax.set_xlim(0, min(150, f[-1]))
        ax.set_xlabel(L("频率 [Hz]", "frequency [Hz]"))
        ax.set_ylabel(L("幅值", "amplitude"))
        ax.axvspan(cfg.EXPECTED_BAND_HZ[0], cfg.EXPECTED_BAND_HZ[1],
                   color="green", alpha=0.10)
        ax.axvline(cfg.RIPPLE_HZ, color="0.5", ls=":", lw=1)
        ax.set_title("%s FFT (Hann)" % lab, fontsize=10)
        ax.grid(alpha=0.3)
    if d.get("df"):
        axes[0].text(0.98, 0.95, "Δf = 1/T = %.4g Hz" % d["df"],
                     transform=axes[0].transAxes, ha="right", fontsize=8)
        if d["df"] >= cfg.EXPECTED_PEAK_HZ:
            axes[0].text(0.98, 0.86,
                         L("Δf ≥ %.1f Hz：记录太短，分辨不出主峰"
                           % cfg.EXPECTED_PEAK_HZ,
                           "Δf ≥ %.1f Hz: record too short to resolve peak"
                           % cfg.EXPECTED_PEAK_HZ),
                         transform=axes[0].transAxes, ha="right", fontsize=8,
                         color="#c5221f")
    if d.get("f_peak"):
        axes[0].annotate("%.3g Hz" % d["f_peak"],
                         xy=(d["f_peak"], np.max(d["amp_u"])), fontsize=9,
                         xytext=(10, -10), textcoords="offset points")
    fig.suptitle(L("图2 流速与压力频谱", "Fig.2 velocity & pressure spectra")
                 + "  |  %s | %s" % (case_tag, datetime.date.today()), fontsize=10)
    _save(fig, "fig2_fft", L("图2 FFT", "Fig.2 FFT"))


def fig_core_audit(d, case_tag):
    """核心审计图：Q(t) vs 管道体积流量 + 残差 (SPEC §10 图3)。"""
    if "q_wind" not in d:
        _skip("fig3_core_audit",
              L("图3 绕组排量 Q(t) 与管道流量对照（核心审计）",
                "Fig.3 core audit"),
              "时刻数 <2。Q(t)=d(V_dy+V_gy)/dt 是对时间求导，"
              "一个时刻求不出导数。这是全套图里最关键的一张，"
              "**必须跑到多个时刻才有**。")
        return
    t = d["t_ms"]
    qw, qp = d["q_wind"], d["q_pipe"]
    fig, (ax, axr) = plt.subplots(2, 1, figsize=(9, 6), sharex=True,
                                  gridspec_kw={"height_ratios": [3, 1]})
    ax.plot(t, qw, lw=1.5, color="#2ca02c", **_mk(len(t)),
            label=L("Q(t)=MASS_SCALE·d(V_dy+V_gy)/dt", "Q(t) from winding volume"))
    ax.plot(t, qp, lw=1.2, ls="--", color="#9467bd", **_mk(len(t)),
            label=L("管道体积流量 mdot_full/ρ", "pipe volumetric flow"))
    ax.axhline(0, color="0.6", lw=0.8)
    ax.set_ylabel(L("体积流量 [m³/s]", "volumetric flow [m³/s]"))
    ax.set_title(L("图3 绕组排量 Q(t) 与管道流量对照 (核心审计)",
                   "Fig.3 winding displacement Q(t) vs pipe flow (core audit)"))
    _stamp(ax, case_tag)
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)

    axr.plot(t, qw - qp, lw=1.0, color="#ff7f0e", **_mk(len(t)))
    axr.axhline(0, color="0.6", lw=0.8)
    axr.set_xlabel(L("时间 [ms]", "time [ms]"))
    axr.set_ylabel(L("残差 [m³/s]", "residual"))
    axr.grid(alpha=0.3)
    _save(fig, "fig3_core_audit", L("图3 核心审计", "Fig.3 core audit"))


def fig_structure(struct, rows, case_tag):
    if not struct:
        _skip("fig4_structure", L("图4 结构位移与支反力", "Fig.4 structural response"),
              "没有可用的结构数据。把 Mechanical 导出的 CSV（列头 "
              "t_ms,uz_top,uz_bottom,uz_mid,Fz_react_top,Fz_react_bottom）"
              "放进 structure_input/ 即可，详见 HOWTO.md §一.5。")
        return
    t = struct.get("t_ms")
    if t is None:
        _skip("fig4_structure", L("图4 结构位移与支反力", "Fig.4 structural response"),
              "结构 CSV 里没有 t_ms 列，列头对不上。")
        return
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    for key, lab, col in (("uz_top", L("顶饼", "top disc"), "#1f77b4"),
                          ("uz_mid", L("中部饼", "mid disc"), "#2ca02c"),
                          ("uz_bottom", L("底饼", "bottom disc"), "#d62728")):
        if key in struct:
            ax.plot(t, struct[key], lw=1.2, label=lab, color=col, **_mk(len(t)))
    ax.set_ylabel(L("轴向位移 uz [mm]", "axial disp uz [mm]"))
    ax.set_title(L("图4 绕组轴向位移与支反力",
                   "Fig.4 winding axial displacement & reactions"))
    _stamp(ax, case_tag)
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)

    for key, lab, col in (("Fz_react_top", L("上压板支反力", "top plate reaction"), "#8c564b"),
                          ("Fz_react_bottom", L("下压板支反力", "bottom plate reaction"), "#e377c2")):
        if key in struct:
            ax2.plot(t, struct[key] / 1e3, lw=1.2, label=lab, color=col, **_mk(len(t)))
    ax2.set_ylabel(L("支反力 [kN]", "reaction [kN]"))
    ax2.set_xlabel(L("时间 [ms]", "time [ms]"))
    ax2.legend(fontsize=8)
    ax2.grid(alpha=0.3)

    # 与流体压力的相位对照
    if rows:
        axp = ax2.twinx()
        axp.plot([r["t_ms"] for r in rows],
                 [r["p_avg"] - np.mean([q["p_avg"] for q in rows]) for r in rows],
                 lw=0.9, ls=":", color="0.4",
                 label=L("管道压力(去均值)", "pipe pressure (demeaned)"))
        axp.set_ylabel(L("压力 [Pa]", "pressure [Pa]"), color="0.4")
        axp.tick_params(axis="y", labelcolor="0.4")
    _save(fig, "fig4_structure", L("图4 结构响应", "Fig.4 structural response"))


def fig_pseudo(rows, case_tag):
    t = [r["t_ms"] for r in rows]
    v = [r["vmax_yx"] for r in rows]
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(t, v, lw=1.3, color="#8c564b", **_mk(len(t)))
    # 对数轴只在确有正值时才开：t=0 的初始场伪速度全是 0，
    # 硬开 log 会让 matplotlib 抛 warning 并画出空坐标系。
    if any(x > 0 for x in v):
        ax.set_yscale("log")
    ax.set_xlabel(L("时间 [ms]", "time [ms]"))
    ax.set_ylabel(L("fluid_yx 最大速度 [m/s]", "fluid_yx max velocity [m/s]"))
    ax.set_title(L("图5 畸变单元伪速度衰减 (审计用，非物理流速)",
                   "Fig.5 distorted-cell pseudo velocity decay (audit only)"))
    _stamp(ax, case_tag)
    ax.grid(alpha=0.3, which="both")
    _save(fig, "fig5_pseudo", L("图5 伪速度", "Fig.5 pseudo velocity"))


def fig_pressure(rows, case_tag):
    t = np.array([r["t_ms"] for r in rows])
    p = np.array([r["p_avg"] for r in rows])
    mean = float(np.mean(p))
    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.plot(t, p, lw=1.2, color="#d62728", label=L("原始压力", "raw pressure"), **_mk(len(t)))
    ax.plot(t, p - mean, lw=1.0, ls="--", color="#1f77b4", **_mk(len(t)),
            label=L("去均值", "demeaned"))
    ax.axhline(mean, color="0.5", ls=":", lw=1)
    ax.annotate(L("静水偏置 ≈ %.4g Pa" % mean, "hydrostatic offset ≈ %.4g Pa" % mean),
                xy=(t[len(t) // 2], mean), fontsize=8, color="0.35",
                xytext=(0, 6), textcoords="offset points")
    ax.set_xlabel(L("时间 [ms]", "time [ms]"))
    ax.set_ylabel(L("面平均静压 [Pa]", "area-avg static pressure [Pa]"))
    ax.set_title(L("图6 管道截面压力时程", "Fig.6 pipe-section pressure history"))
    _stamp(ax, case_tag)
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)
    _save(fig, "fig6_pressure", L("图6 压力时程", "Fig.6 pressure history"))


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

HTML_CSS = """
body{font-family:"Segoe UI",Roboto,"Microsoft YaHei",sans-serif;margin:0;
     background:#f6f7f9;color:#1c1e21}
.wrap{max-width:1080px;margin:0 auto;padding:24px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:#666;font-size:13px;margin-bottom:18px}
.card{background:#fff;border:1px solid #e3e5e8;border-radius:8px;padding:16px;
      margin-bottom:18px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid #eceef0;padding:7px 9px;text-align:left;
      vertical-align:top}
th{background:#fafbfc;font-weight:600}
td.v{font-family:Consolas,monospace;white-space:nowrap}
.badge{display:inline-block;padding:2px 9px;border-radius:11px;font-size:11px;
       font-weight:700;letter-spacing:.3px}
.PASS{background:#e5f6ea;color:#137333}
.FAIL{background:#fce8e6;color:#c5221f}
.WARN{background:#fef7e0;color:#b06000}
.INFO{background:#e8f0fe;color:#1967d2}
img{width:100%;height:auto;border:1px solid #e3e5e8;border-radius:5px}
.meta{font-size:12px;color:#444}
.meta code{background:#f1f3f4;padding:1px 5px;border-radius:3px}
.log{font-family:Consolas,monospace;font-size:11.5px;color:#555;
     max-height:220px;overflow:auto;white-space:pre-wrap}
.stop{background:#c5221f;color:#fff;padding:12px 16px;border-radius:6px;
      font-weight:700;margin-bottom:18px}
.concl{background:#fff;border:2px solid #1a73e8;border-radius:8px;
      padding:18px 20px;margin-bottom:18px}
.concl h2{margin:0 0 10px;font-size:17px;color:#1a73e8}
.concl li{margin:6px 0;line-height:1.6}
.concl .big{font-size:15px;font-weight:700}
.concl .bad{color:#c5221f}
.warnbar{background:#fef7e0;border:1px solid #f0c36d;color:#8a5a00;
      padding:11px 15px;border-radius:6px;margin-bottom:18px;font-size:13px}
"""



def conclusion_html(audit, rows, man, area):
    """报告首页的"人话版结论"。

    审计表回答的是"数据可不可信"，读起来像体检单；这一段回答的是
    "仿真说明了什么"。两次被反馈"报告很迷糊"，所以把结论提到最前面，
    审计表留在下面当依据。
    """
    L = ["<div class='concl'><h2>结论（先看这里）</h2><ul>"]
    bad = audit.failed()

    if bad:
        L.append("<li class='big bad'>这份报告<u>不能用于论文</u> —— "
                 "有 %d 项硬性检查没过：%s。<br>"
                 "下面的数字在修好之前不要引用。</li>"
                 % (len(bad), "；".join(b["name"] for b in bad)))
    else:
        L.append("<li class='big'>数据可信：%d 项硬性检查全部通过。</li>"
                 % sum(1 for i in audit.items if i["blocking"]))

    if rows:
        u = np.array([r["u_avg_signed"] for r in rows])
        t = np.array([r["t_ms"] for r in rows])
        i = int(np.argmax(np.abs(u)))
        pk = abs(float(u[i]))
        thr = getattr(cfg, "RELAY_THRESHOLD", None)
        extra = ""
        if thr and pk > 0:
            extra = ("，约为继电器阈值 %.2g m/s 的 <b>1/%.0f</b>"
                     % (thr, thr / pk)) if pk < thr else                     ("，已达阈值 %.2g m/s 的 <b>%.1f 倍</b>" % (thr, pk / thr))
        L.append("<li><b>继电器油管流速</b>：窗口内峰值 <b>%.3g m/s</b>"
                 "（%.4g ms）%s。<br>"
                 "<span style='color:#666'>注意这是<b>截面平均</b>流速 —— "
                 "继电器判据用的就是这个口径；云图上某一点的读数会更高，"
                 "层流管流轴线可达均值的 1.2~2 倍，两者都对。</span></li>"
                 % (pk, t[i], extra))

        # 是否还在增长：末段 1/4 的包络 vs 前面
        if len(u) >= 20:
            q = len(u) // 4
            if np.max(np.abs(u[-q:])) > 1.15 * np.max(np.abs(u[q:2 * q])):
                L.append("<li class='bad'>流速到窗口末端<b>仍在增长</b>，"
                         "真实峰值可能在数据窗口之外 —— 下结论要谨慎。</li>")

        p = np.array([r["p_avg"] for r in rows])
        L.append("<li><b>管道压力</b>：去均值峰值 %.4g Pa（%.4g ms）。</li>"
                 % (float(np.max(np.abs(p - p.mean()))),
                    t[int(np.argmax(np.abs(p - p.mean())))]))

    warns = audit.warnings()
    if warns:
        L.append("<li><b>还没关上的口子</b>（不拦路，但影响结论解读）："
                 "%s。详见下方审计表。</li>"
                 % "；".join(w["name"] for w in warns))

    L.append("</ul></div>")
    return "".join(L)


def build_html(meta, audit, log, outdir, rows=None, man=None, area=None):
    parts = ["<!doctype html><html><head><meta charset='utf-8'>",
             "<title>%s</title><style>%s</style></head><body><div class='wrap'>"
             % (meta["title"], HTML_CSS)]

    parts.append("<h1>%s</h1>" % meta["title"])
    parts.append("<div class='sub'>%s</div>" % meta["subtitle"])
    parts.append(conclusion_html(audit, rows or [], man or {}, area))

    if audit.failed():
        parts.append("<div class='stop'>STOP — %d 项 SMOKE 断言 FAIL，禁止据此跑全量 "
                     "(SPEC §7 / R5)</div>" % len(audit.failed()))
    warns = audit.warnings()
    if warns:
        parts.append("<div class='warnbar'><b>%d 项提醒（不拦路）</b>：%s</div>"
                     % (len(warns), "；".join(w["name"] for w in warns)))

    parts.append("<div class='card'><b>运行元信息</b><div class='meta'><table>")
    for k, v in meta["rows"]:
        parts.append("<tr><th style='width:210px'>%s</th><td class='v'>%s</td></tr>"
                     % (k, v))
    parts.append("</table></div></div>")

    parts.append("<div class='card'><b>审计表</b><table>"
                 "<tr><th style='width:290px'>项目</th><th style='width:180px'>值</th>"
                 "<th style='width:70px'>判定</th><th>说明</th></tr>")
    for it in audit.items:
        parts.append("<tr><td>%s</td><td class='v'>%s</td>"
                     "<td><span class='badge %s'>%s</span></td><td>%s</td></tr>"
                     % (it["name"], it["value"], it["verdict"], it["verdict"],
                        it["note"]))
    parts.append("</table></div>")

    for name, title, b64 in FIGS:
        parts.append("<div class='card'><b>%s</b><br><br>"
                     "<img alt='%s' src='data:image/png;base64,%s'></div>"
                     % (title, name, b64))

    if SKIPPED:
        parts.append("<div class='card'><b>没有生成的图（%d 张）"
                     "—— 以下是原因，不是出错</b><table>"
                     "<tr><th style='width:280px'>图</th><th>为什么没有</th></tr>"
                     % len(SKIPPED))
        for name, title, why in SKIPPED:
            parts.append("<tr><td>%s<br><span style='color:#888;font-size:11px'>"
                         "%s.png</span></td><td>%s</td></tr>" % (title, name, why))
        parts.append("</table></div>")

    if log:
        parts.append("<div class='card'><b>解析 / 容错日志</b>"
                     "<div class='log'>%s</div></div>"
                     % "\n".join(x.replace("&", "&amp;").replace("<", "&lt;")
                                 for x in log))

    parts.append("</div></body></html>")

    path = os.path.join(outdir, "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(parts))
    return path


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default=None, help="raw 目录（默认取 manifest）")
    args = ap.parse_args()

    cfg.ensure_dirs()
    cfg.assert_ready_for_extract()      # MASS_SCALE / SIGN_CONVENTION 必须已定 (R5)

    log = []
    man = load_manifest(args.raw)
    rows, missing = collect(man, log)

    if missing:
        log.append("共 %d 个时刻不完整被跳过: %s"
                   % (len(missing), missing[:20]))
    if not rows:
        raise SystemExit("STOP: 没有任何时刻解析成功。看 work/extract_transcript.txt。")

    areas = collect_areas(man)
    if areas:
        # 逐步都量了 -> 用中位数做断言基准，比单点稳
        area = float(np.median(list(areas.values())))
    else:
        area = parse_report(os.path.join(cfg.WORK_DIR, "extract_area.txt"))

    # SPEC §2 的目录名精度是分钟；同一分钟内跑两次会撞目录并把上一次的报告覆盖掉
    # （实测撞过：真实数据的报告被紧接着的合成数据报告盖了）。加后缀避开。
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    outdir = os.path.join(cfg.OUTPUT_DIR, "report_%s" % stamp)
    if os.path.exists(outdir):
        for k in range(2, 100):
            alt = "%s_%d" % (outdir, k)
            if not os.path.exists(alt):
                outdir = alt
                break
    os.makedirs(outdir, exist_ok=True)

    csv_path = write_csv(rows, outdir)

    audit = Audit()

    # 算例身份交叉校验：manifest 记的是数据实际来自哪个算例，
    # 如果它和当前 config 指向的算例对不上，说明 config 改了但数据没重跑 ——
    # 再往下走就是"拿甲工况的数据出乙工况的报告"，必须拦死。
    man_case = str(man.get("case", ""))
    man_dir = os.path.dirname(man_case)
    if man_dir and os.path.normcase(man_dir) != os.path.normcase(cfg.CASE_DIR):
        audit.add("算例身份一致性", "不一致", "FAIL",
                  "数据来自 %s，而 config.CASE_DIR 现在指向 %s。"
                  "多半是换了工况但没重跑提取 —— 先跑 run_report.bat 重新提取，"
                  "别拿旧数据出新工况的报告。" % (man_dir, cfg.CASE_DIR),
                  blocking=True)

    smoke_assertions(audit, rows, area)
    audit_area_stability(audit, areas)
    d = physics_audit(audit, rows, area)

    # per_step 模式的关键自检：网格真的在动吗？
    # 如果每步读的 cas 其实是同一个网格（或者根本没重读 cas），
    # V_sum 会逐步完全相同，Q(t)=d(V_sum)/dt 恒等于 0 —— 核心审计图直接废掉，
    # 而且图上看起来只是"一条平线"，不炸不报错。必须显式拦下来。
    if man.get("per_step_cas") and len(rows) > 1:
        vs = np.array([r["V_sum"] for r in rows], float)
        rel = (float(vs.max()) - float(vs.min())) / abs(float(vs.mean()))
        audit.add("V_sum 逐步变化量", "%.3g %%" % (rel * 100),
                  "PASS" if rel > 1e-9 else "FAIL",
                  "per_step 模式下每步读当步 cas，网格在动，V_dy+V_gy 必须逐步不同。"
                  "完全不变说明网格没真的更新（cas 没重读、或每步 cas 其实是同一个），"
                  "此时 Q(t) 恒为 0，SPEC §3.2 的核心审计不成立。",
                  blocking=True)

    struct = load_structure(log, is_fake_run=(man.get("mode") == "FAKE"))
    case_tag = os.path.basename(str(man.get("case", "?")))

    fig_velocity(rows, case_tag)
    fig_fft(d, case_tag)
    fig_core_audit(d, case_tag)
    fig_structure(struct, rows, case_tag)
    fig_pseudo(rows, case_tag)
    fig_pressure(rows, case_tag)

    # 单独存 PNG（除内嵌 HTML 外，论文直接取用）
    for name, _title, b64 in FIGS:
        with open(os.path.join(outdir, name + ".png"), "wb") as f:
            f.write(base64.b64decode(b64))

    meta = {
        "title": "变压器 FSI 后处理报告 — %s" % case_tag,
        "subtitle": "生成于 %s | 模式 %s | %d 个时刻"
                    % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                       man.get("mode", "?"), len(rows)),
        "rows": [
            ("算例 case", man.get("case", "?")),
            ("模式", "%s / %s" % (
                man.get("mode", "?"),
                "per_step 每步一对 cas+dat" if man.get("per_step_cas")
                else "single 一个 cas + N 个 dat")),
            ("时刻数 (成功/请求)", "%d / %d" % (len(rows), len(man["indices"]))),
            ("时间步 dt", "%g s" % man.get("dt", cfg.DT)),
            ("监测面", "%s @ %s=%g m, 限定 zone=%s"
             % (man.get("monitor_surface"), cfg.MONITOR_AXIS, cfg.MONITOR_VALUE,
                cfg.ZONES.get(cfg.MONITOR_RESTRICT_ZONE))),
            ("实测面积", "%s m²%s"
             % ("%.6g" % area if area else "—",
                "（%d 步实测的中位数）" % len(areas) if areas else "")),
            ("MASS_SCALE", str(cfg.MASS_SCALE)),
            ("SIGN_CONVENTION", "%s (正 = 朝油枕)" % cfg.SIGN_CONVENTION),
            ("ρ_ref / 声速", "%g kg/m³ / %.1f m/s" % (cfg.RHO_REF, cfg.SOUND_SPEED)),
            ("results.csv", csv_path),
        ],
    }

    html = build_html(meta, audit, log, outdir, rows, man, area)

    print("results.csv : %s" % csv_path)
    print("report.html : %s" % html)
    print("PNG         : %d 张 (300 dpi)" % len(FIGS))
    if SKIPPED:
        print("未生成      : %d 张 —— 原因如下（不是出错）:" % len(SKIPPED))
        for name, _title, why in SKIPPED:
            print("   · %-18s %s" % (name, why))
    print("\n审计:")
    for it in audit.items:
        print("  [%-4s] %-34s %s   %s"
              % (it["verdict"], it["name"], it["value"], it["note"]))

    warns = audit.warnings()
    if warns:
        print("\n提醒（不拦路，但影响结论解读）:")
        for it in warns:
            print("   ! %s = %s : %s" % (it["name"], it["value"], it["note"]))

    bad = audit.failed()
    if bad:
        print("\n" + "=" * 66)
        print("STOP: %d 项 SMOKE 断言 FAIL —— 禁止带病跑全量 (SPEC §7 / R5)" % len(bad))
        for it in bad:
            print("   - %s = %s : %s" % (it["name"], it["value"], it["note"]))
        print("=" * 66)
        sys.exit(1)


if __name__ == "__main__":
    main()
