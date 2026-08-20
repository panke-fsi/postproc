# -*- coding: utf-8 -*-
"""
A 级测试用合成数据生成器 (SPEC §5)。

本机没有 dat，但整条 解析 -> results.csv -> 图 -> 审计 -> HTML 必须能端到端跑通。
所以这里**不是**直接吐一个 results.csv，而是伪造 Fluent 报告 txt 的原始格式，
连 report.py 的容错解析器一起验证 —— 覆盖面比直接给 csv 大。

    python make_fake_data.py            # 生成 raw txt (默认，覆盖面最大)
    python make_fake_data.py --csv      # 额外直接生成 results.csv
    python make_fake_data.py --n 150    # 时刻数

合成物理（按 SPEC §5 给定）
    u(t)   = 0.01 * sin(2π·4.3t) * 包络 + 1e-4 * sin(2π·100t) + 噪声
    V(t)   = 常数 + 1e-6 量级振荡，且构造成 d(V_dy+V_gy)/dt == u·A_half
             这样核心审计图 (SPEC §10 图3) 应当给出接近 1 的比值 —— 若 report.py
             算出来不是 1，说明是 report.py 的错，不是数据的错。
    p(t)   = 静水偏置 + 低频 + 100 Hz 纹波
    vmax   = 数 m/s 起，指数衰减（畸变单元伪速度）
"""

import argparse
import math
import os
import random

import config as cfg

RAW = "raw"

# --------------------------------------------------------------------------
# Fluent 报告格式复刻（对照实测 probe_*.txt 逐字段核对过）
# --------------------------------------------------------------------------

SURF_TMPL = '''\
                         "Surface Integral Report"

{header}
{title:>32s} {unit:>20s}
-------------------------------- --------------------
{name:>32s} {value:>20s}
'''

VOL_TMPL = '''\
                          "Volume Integral Report"

{header}
{title:>32s} {unit:>20s}
-------------------------------- --------------------
{name:>32s} {value:>20s}
                ---------------- --------------------
{net:>32s} {value2:>20s}
'''

FLUX_HEAD = '''\
                          "Flux Report"

{title:>32s} {unit:>20s}
-------------------------------- --------------------
'''


def _num(x):
    """Fluent 打数字的样子：普通值用定点，极小值用科学计数。"""
    if x == 0:
        return "0"
    if abs(x) < 1e-4 or abs(x) >= 1e6:
        return "%.8e" % x
    return "%.9g" % x


def write_surf(path, title, unit, name, value, header=""):
    with open(path, "w", encoding="ascii") as f:
        f.write(SURF_TMPL.format(header=header, title=title, unit=unit,
                                 name=name, value=_num(value)))


def write_vol(path, title, unit, name, value, header=""):
    with open(path, "w", encoding="ascii") as f:
        f.write(VOL_TMPL.format(header=header, title=title, unit=unit,
                                name=name, value=_num(value),
                                net="Net", value2=_num(value)))


def write_flux(path, zones, net):
    with open(path, "w", encoding="ascii") as f:
        f.write(FLUX_HEAD.format(title="Mass Flow Rate", unit="[kg/s]"))
        for zname, val in zones:
            f.write("%32s %20s\n" % (zname, _num(val)))
        f.write("                ---------------- --------------------\n")
        f.write("%32s %20s\n" % ("Net", _num(net)))


# --------------------------------------------------------------------------
# 合成信号
# --------------------------------------------------------------------------

def synth(nsteps, seed=20260810):
    rng = random.Random(seed)

    A_half = cfg.AREA_HALF            # 用名义值，report 侧再用实测面积
    rho = cfg.RHO_REF
    dt = cfg.DT

    f_main = cfg.EXPECTED_PEAK_HZ     # 4.3 Hz 主频
    f_ripple = cfg.RIPPLE_HZ          # 100 Hz 纹波

    rows = []
    v_sum = cfg.V_DY_NOMINAL + cfg.V_GY_NOMINAL   # 积分初值
    for i in range(nsteps):
        n = i + 1
        t = n * dt

        env = math.exp(-t / 0.12) * (1.0 - math.exp(-t / 0.008))
        # u_signed = 物理量，正 = 朝油枕
        u_signed = (0.010 * math.sin(2 * math.pi * f_main * t) * env
                    + 1.0e-4 * math.sin(2 * math.pi * f_ripple * t)
                    + rng.gauss(0.0, 2.0e-5))
        # Fluent 报告的是**原始** x-velocity；report.py 会再乘 SIGN_CONVENTION 还原。
        # 这一步不能省：绕组胀大(dV>0)把油挤向油枕，而油枕在 -x 侧，
        # 所以原始 x-velocity 与"朝油枕为正"差一个符号 (SPEC R2)。
        u = cfg.SIGN_CONVENTION * u_signed

        # 体积：使 d(V_sum)/dt == u_signed * A_half（半模口径）
        v_sum += u_signed * A_half * dt
        frac_dy = cfg.V_DY_NOMINAL / (cfg.V_DY_NOMINAL + cfg.V_GY_NOMINAL)
        v_dy = v_sum * frac_dy
        v_gy = v_sum * (1.0 - frac_dy)

        # 压力：静水偏置 + 低频包络 + 100 Hz 小纹波
        p = (1.85e4
             + 4.0e3 * math.sin(2 * math.pi * f_main * t - math.pi / 2) * env
             + 60.0 * math.sin(2 * math.pi * f_ripple * t)
             + rng.gauss(0.0, 5.0))

        # 畸变单元伪速度：数 m/s 起，衰减
        vmax = 4.5 * math.exp(-t / 0.03) + 0.02 + abs(rng.gauss(0, 0.002))

        mdot_half = rho * u * A_half
        net_flux = rng.gauss(0.0, 1.0e-9)

        rows.append(dict(n=n, t=t, u=u, u_signed=u_signed,
                         mdot_half=mdot_half, p=p,
                         v_dy=v_dy, v_gy=v_gy, vmax=vmax, net_flux=net_flux))
    return rows


# --------------------------------------------------------------------------

FLUX_ZONE_NAMES = [
    "interface_dy", "interface_gy", "outlet",
    "wall-fluid_yx_fluid_yx", "wall-fluid_yzyg_fluid__yz",
    "wall-fluid_yzyg_fluid_yg",
]


def emit_raw(rows):
    raw_dir = os.path.join(cfg.WORK_DIR, RAW)
    os.makedirs(raw_dir, exist_ok=True)
    surf = cfg.MONITOR_SURFACE

    for r in rows:
        n = r["n"]
        p = lambda q: os.path.join(raw_dir, "%s_%05d.txt" % (q, n))

        write_surf(p("u"), "X Velocity", "[m/s]", surf, r["u"],
                   header="           Area-Weighted Average")
        write_surf(p("mdot"), "Mass Flow Rate", "[kg/s]", surf, r["mdot_half"])
        write_surf(p("p"), "Static Pressure", "[Pa]", surf, r["p"],
                   header="           Area-Weighted Average")
        write_vol(p("vdy"), "Total Volume", "[m^3]",
                  cfg.ZONES["winding_dy"], r["v_dy"])
        write_vol(p("vgy"), "Total Volume", "[m^3]",
                  cfg.ZONES["winding_gy"], r["v_gy"])
        write_vol(p("vmax"), "Velocity Magnitude", "[m/s]",
                  cfg.ZONES["tank"], r["vmax"], header="                             Max")

        share = r["net_flux"] / len(FLUX_ZONE_NAMES)
        write_flux(p("flux"), [(z, share) for z in FLUX_ZONE_NAMES], r["net_flux"])

    # 监测面面积（extract.jou 也会写一份）
    write_surf(os.path.join(cfg.WORK_DIR, "extract_area.txt"),
               "Area", "[m^2]", surf, cfg.AREA_HALF * 1.0052)

    # flow-time 交叉核对日志（模仿 extract_transcript.txt 里的哨兵行）
    with open(os.path.join(cfg.WORK_DIR, "extract_transcript.txt"),
              "w", encoding="utf-8") as f:
        f.write("### synthetic transcript (A level test) ###\n")
        for r in rows:
            f.write('(###FLOWTIME### %d %.6g)\n' % (r["n"], r["t"]))
            f.write("###STEP-%05d-DONE###\n" % r["n"])

    return raw_dir, len(rows)


def emit_manifest(rows):
    import json
    man = {
        "mode": "FAKE",
        "indices": [r["n"] for r in rows],
        "quantities": ["u", "mdot", "p", "vdy", "vgy", "vmax", "flux"],
        "raw_dir": os.path.join(cfg.WORK_DIR, RAW),
        "dt": cfg.DT,
        "case": "SYNTHETIC — A 级测试，非真实算例",
        "monitor_surface": cfg.MONITOR_SURFACE,
        "zones": cfg.ZONES,
    }
    path = os.path.join(cfg.WORK_DIR, "manifest.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(man, f, indent=2, ensure_ascii=False)
    return path


SYNTHETIC_MARK = "# SYNTHETIC-DEMO-DATA"


def emit_structure(rows):
    """结构侧降级接口 CSV (SPEC §9)。位移 0.1~1mm 量级。

    文件名带 SYNTHETIC、且首行写死一个标记 —— 因为这个文件**很容易被误用**：
    它跟真实导出的结构 CSV 放在同一个目录、同样的列名，report.py 会照单全收。
    真出过事：合成文件被一起拷到结果机，报告的图 4 画的是假数据，
    而日志里只淡淡写了一句"使用降级接口"，不盯着看根本发现不了。
    现在 report.py 见到这个标记、而当前又不是合成数据模式，就会拒用并大声报警。
    """
    os.makedirs(cfg.STRUCT_INPUT_DIR, exist_ok=True)
    path = os.path.join(cfg.STRUCT_INPUT_DIR, "structure_SYNTHETIC_DEMO.csv")
    f_main = cfg.EXPECTED_PEAK_HZ
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(SYNTHETIC_MARK + "  —— 合成演示数据，不是真实仿真结果，"
                "真实运行时 report.py 会拒绝使用本文件\n")
        f.write("t_ms,uz_top,uz_bottom,uz_mid,Fz_react_top,Fz_react_bottom\n")
        for r in rows:
            t = r["t"]
            env = math.exp(-t / 0.12) * (1.0 - math.exp(-t / 0.008))
            ph = 2 * math.pi * f_main * t
            uz_top = 0.85 * math.sin(ph) * env           # mm
            uz_bot = -0.80 * math.sin(ph) * env
            uz_mid = 0.15 * math.sin(ph + 0.4) * env
            fz_top = -8.678e4 * 0.5 * math.sin(ph) * env  # N，半模 ×0.5
            fz_bot = 8.678e4 * 0.5 * math.sin(ph) * env
            f.write("%.6g,%.6g,%.6g,%.6g,%.6g,%.6g\n"
                    % (t * 1000.0, uz_top, uz_bot, uz_mid, fz_top, fz_bot))
    return path


def emit_csv(rows):
    """可选：直接给 results.csv（跳过解析器）。"""
    path = os.path.join(cfg.WORK_DIR, "results_synthetic.csv")
    scale = 2.0
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("t_ms,u_avg_signed,mdot_half,mdot_full,p_avg,"
                "V_dy,V_gy,V_sum,vmax_yx,net_flux_all_bc\n")
        for r in rows:
            sgn = cfg.SIGN_CONVENTION
            f.write("%.6g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g\n"
                    % (r["t"] * 1000.0, r["u_signed"], sgn * r["mdot_half"],
                       sgn * r["mdot_half"] * scale, r["p"], r["v_dy"], r["v_gy"],
                       r["v_dy"] + r["v_gy"], r["vmax"], r["net_flux"]))
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=150, help="时刻数 (默认 150)")
    ap.add_argument("--csv", action="store_true", help="额外生成 results.csv")
    args = ap.parse_args()

    cfg.ensure_dirs()
    rows = synth(args.n)

    raw_dir, n = emit_raw(rows)
    print("raw   : %d 个时刻 x 7 个量 -> %s" % (n, raw_dir))
    print("manif : %s" % emit_manifest(rows))
    print("struct: %s" % emit_structure(rows))
    if args.csv:
        print("csv   : %s" % emit_csv(rows))
    print("\n下一步:  python report.py")


if __name__ == "__main__":
    main()
