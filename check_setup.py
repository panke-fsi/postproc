# -*- coding: utf-8 -*-
"""开跑前自检：确认这份代码是最新的、关键设置是对的。

    python check_setup.py

放在 postproc 文件夹里运行。只读，不改任何东西。
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def read(name):
    try:
        return io.open(os.path.join(HERE, name), encoding="utf-8").read()
    except OSError:
        return ""


def main():
    import config as c
    ok = True

    print("=" * 62)
    print(" 关键设置")
    print("=" * 62)
    print("  PROJECT_ROOT   : %s" % c.PROJECT_ROOT)
    print("  存在吗         : %s" % ("是" if os.path.isdir(c.PROJECT_ROOT) else "**否！路径不对**"))
    print("  RUN_MODE       : %s" % c.RUN_MODE)
    print("  监测面         : %s = %g m   限定 zone=%s"
          % (c.MONITOR_AXIS, c.MONITOR_VALUE,
             c.ZONES.get(c.MONITOR_RESTRICT_ZONE)))
    print("  测的速度分量   : %s-velocity（带符号，穿过管子的那个分量）" % c.MONITOR_AXIS)
    print("  期望截面积     : 半截面 %.6g / 整截面 %.6g m²"
          % (c.AREA_HALF, c.AREA_FULL))
    print("  MASS_SCALE     : %s      SIGN_CONVENTION : %s"
          % (c.MASS_SCALE, c.SIGN_CONVENTION))
    if not os.path.isdir(c.PROJECT_ROOT):
        ok = False

    print("")
    print("=" * 62)
    print(" 代码版本自检（缺任何一项都会让你白跑一轮）")
    print("=" * 62)
    rx, mj, rp, dv = (read("run_extract.py"), read("make_journal.py"),
                      read("report.py"), read("discover.py"))
    checks = [
        ("改监测面位置会让旧数据自动作废", "monitor_axis" in rx and "case_fingerprint" in rx),
        ("面积=0 的步不算已完成",         'vals.get("area"' in mj),
        ("第一步就验面积、不对立即停",     "第一步就发现监测面不对" in rx),
        ("报告首页有人话版结论",           "conclusion_html" in rp),
        ("zone 撞车不瞎猜",               "ambiguous" in dv),
        ("换算例数据不串味",               "guard_case_identity" in rx),
        ("报告与算例身份交叉校验",         "算例身份一致性" in rp),
        ("合成数据闸门",                   "SYNTHETIC-DEMO-DATA" in rp),
        ("测速分量跟随监测面法向",         "cfg.MONITOR_AXIS, out(" in mj),
    ]
    for name, good in checks:
        print("  [%s] %s" % ("OK  " if good else "缺失", name))
        if not good:
            ok = False

    # 残留数据
    raw = os.path.join(c.WORK_DIR, "raw")
    n_txt = len([f for f in os.listdir(raw) if f.endswith(".txt")]) \
        if os.path.isdir(raw) else 0
    print("")
    print("  work/raw 里已有 %d 个 txt%s"
          % (n_txt, "（换了口径会自动归档，不用手工清）" if n_txt else "（干净）"))

    print("")
    print("=" * 62)
    if ok:
        print(" 全部通过 —— 可以跑 run_report.bat")
    else:
        print(" **有问题，先解决上面标记的项再跑**")
        print(" 代码缺项 -> 从仓库（github.com/panke-fsi/postproc）重新拷一份")
    print("=" * 62)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
