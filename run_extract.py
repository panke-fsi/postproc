# -*- coding: utf-8 -*-
"""
提取驱动器 —— **一个时刻起一个 Fluent 进程**，逐步跑完并实时报进度。

    python run_extract.py            # 按 config.RUN_MODE 跑
    python run_extract.py --from 80  # 只跑编号 >= 80 的
    python run_extract.py --redo     # 忽略已完成，全部重跑

为什么不是"一个会话循环 151 步"
------------------------------
原来就是那么做的，实测在这个算例上崩了：

    ###STEP-00000-DONE###                                   <- 第 1 步完整成功
    <HOSTNAME> is already loaded (21.9727).
    Node 999999: Process 31648: Received signal SIGSEGV.    <- 读第 2 个 cas 时段错误

算例带 dynamic zones (fsi_gy/fsi_dy) + many-to-many mesh interface，
**同一个 Fluent 会话里连续 read-case 会踩到已知不稳定路径**。
一个时刻一个进程 = 每个进程只读一次 case，没有状态累积；
而"干净地读一次 case"这个动作已被 probe 和单时刻运行反复证明是稳的。

附带好处（都是单会话方案给不了的）：
  * 某一步崩了只丢那一步，后面继续；
  * 实时进度 + 剩余时间预估，不再是"窗口一动不动不知死活"；
  * 随时 Ctrl-C 停下，已完成的步数全部保留，下次接着跑。
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import time

import config as cfg
import make_journal as mj
from fluent_parse import parse_report

STEP_TIMEOUT = 3600          # 单步硬超时（秒）。超了判失败并继续下一步。


def _fmt_dur(sec):
    if sec is None or sec != sec:
        return "?"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%dh%02dm" % (h, m)
    if m:
        return "%dm%02ds" % (m, s)
    return "%ds" % s


def case_fingerprint():
    """标识"这批 raw 数据是用什么口径、从哪个算例提出来的"。

    **不能只记算例路径**。实测踩过：改了监测面位置（MONITOR_AXIS/VALUE）后重跑，
    断点续跑认为旧数据"已完成"而跳过，结果一份报告里混了两套监测面定义的数据 ——
    43 步用新位置（面积 0.00254）、108 步用旧位置（面积 0），审计到最后才发现。
    所以凡是**会改变提取结果口径**的配置都要进指纹：监测面定义、zone 映射、
    以及折算/符号约定。任何一项变了，旧数据就必须作废重跑。
    """
    return {"case_dir": cfg.CASE_DIR,
            "cas_template": cfg.CAS_TEMPLATE,
            "dat_template": cfg.DAT_TEMPLATE,
            "monitor_axis": cfg.MONITOR_AXIS,
            "monitor_value": cfg.MONITOR_VALUE,
            "monitor_zone": cfg.MONITOR_RESTRICT_ZONE,
            "zones": dict(sorted(cfg.ZONES.items())),
            "mass_scale": cfg.MASS_SCALE,
            "sign": cfg.SIGN_CONVENTION}


def guard_case_identity(raw_dir):
    """防止换工况后把两个算例的数据混在一份报告里。

    断点续跑是看 work/raw 里有没有完整文件来判断"这步跑过了"。
    换了工况却没清 work/ 的话，它会说"151 个时刻已完成，跳过"，
    然后**拿旧工况的数据出新工况的报告**，标题还写着新算例名 ——
    不报任何错，纯靠人眼根本发现不了。所以这里按算例指纹把关：
    发现 raw 里躺的是别的算例的数据，就整个归档到一边（不删，可回溯），
    再从空目录开始。
    """
    os.makedirs(raw_dir, exist_ok=True)
    idf = os.path.join(raw_dir, "_case_id.json")
    cur = case_fingerprint()

    old = None
    if os.path.exists(idf):
        try:
            with open(idf, "r", encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = None

    has_data = any(f.endswith(".txt") for f in os.listdir(raw_dir))

    if has_data and old != cur:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        arch = os.path.join(cfg.WORK_DIR, "raw_archived_%s" % stamp)
        shutil.move(raw_dir, arch)
        os.makedirs(raw_dir, exist_ok=True)
        diff = [k for k in cur if (old or {}).get(k) != cur[k]] if old else ["（无标识）"]
        print("!" * 66)
        print("检测到 work/raw 里的数据**口径已变**，不能接着用：")
        print("   变了的项: %s" % ", ".join(diff))
        print("   原来 case: %s" % ((old or {}).get("case_dir") or "（无标识，可能是旧版本留下的）"))
        print("   现在 case: %s" % cur["case_dir"])
        print("已把旧数据整个归档到: %s" % arch)
        print("（没有删除，需要的话可以取回；本次从空目录重新开始）")
        print("!" * 66)
        print("")

    with open(idf, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2, ensure_ascii=False)


def run_one(n, jou_dir, log_dir):
    """跑一个时刻。返回 (ok, 秒数, 日志路径)。"""
    # 目标文件必须先删干净：Fluent 写已存在的文件会多问一句，
    # 那一问会把 journal 的下一行当答案吃掉（实测踩过）。
    for p in mj.step_targets(n):
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass

    jou = os.path.join(jou_dir, "step_%05d.jou" % n)
    with open(jou, "w", encoding="utf-8", newline="\n") as f:
        f.write(mj.build_step(n))

    log = os.path.join(log_dir, "step_%05d.log" % n)
    cmd = [cfg.FLUENT_EXE, cfg.FLUENT_DIM]
    if cfg.FLUENT_EXTRA:
        cmd += cfg.FLUENT_EXTRA.split()
    cmd += ["-t%d" % cfg.FLUENT_NPROC, "-wait"]

    t0 = time.time()
    try:
        with open(jou, "r", encoding="utf-8") as fin, \
                open(log, "w", encoding="utf-8", errors="replace") as fout:
            subprocess.run(cmd, stdin=fin, stdout=fout,
                           stderr=subprocess.STDOUT, cwd=cfg.WORK_DIR,
                           timeout=STEP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, time.time() - t0, log
    except OSError as exc:
        print("   启动 Fluent 失败: %s" % exc)
        return False, time.time() - t0, log

    # 以"数据是否真的产出并能解析"为准，不看退出码 ——
    # Fluent 崩溃时退出码不可靠，而文件在不在是硬事实。
    return mj.step_complete(n), time.time() - t0, log


def why_failed(log_path):
    """从一步的日志里挑出最可能的失败原因，一句话。"""
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return "没有日志"
    low = txt.lower()
    if "sigsegv" in low or "process exited without calling finalize" in low:
        return "Fluent 段错误 (SIGSEGV) —— 求解器自身崩了"
    if "license" in low and "error" in low:
        return "license 取不到"
    if "not enough memory" in low or "out of memory" in low or "malloc" in low:
        return "内存不足"
    if "invalid command" in low:
        return "TUI 命令不被识别（见 TUI_VERIFICATION.md）"
    if "###step" not in low:
        return "Fluent 启动即退出，一步没跑"
    return "原因不明，看日志: %s" % log_path


def merge_transcript(log_dir, indices):
    """把各步日志里的哨兵行汇总成一份 transcript，供 report.py 交叉核对时间轴。"""
    out = os.path.join(cfg.WORK_DIR, "extract_transcript.txt")
    with open(out, "w", encoding="utf-8") as w:
        for n in indices:
            p = os.path.join(log_dir, "step_%05d.log" % n)
            if not os.path.exists(p):
                continue
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "###" in line:
                        w.write(line)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", type=int, default=None,
                    help="只跑编号 >= 该值的时刻")
    ap.add_argument("--redo", action="store_true",
                    help="忽略断点，已完成的也重跑")
    args = ap.parse_args()

    cfg.ensure_dirs()
    cfg.assert_paths_ok()
    cfg.assert_ready_for_extract()

    mode = cfg.run_mode().upper()
    all_indices = mj.target_indices()
    if not all_indices:
        raise SystemExit("STOP: 没有可处理的时刻编号。")
    if args.start is not None:
        all_indices = [n for n in all_indices if n >= args.start]

    jou_dir = os.path.join(cfg.WORK_DIR, "jou")
    log_dir = os.path.join(cfg.WORK_DIR, "logs")
    os.makedirs(jou_dir, exist_ok=True)
    os.makedirs(log_dir, exist_ok=True)

    # 换工况保护：raw 里若是别的算例的数据，先归档再开跑
    guard_case_identity(os.path.join(cfg.WORK_DIR, mj.RAW_DIRNAME))

    # single-cas 模式下面积写的是共用的 extract_area.txt；Fluent 对已存在的
    # 文件是**追加**，多轮跑下来会越堆越长。开跑前清一次，解析取最后一段即可。
    if not cfg.per_step_cas():
        area_f = os.path.join(cfg.WORK_DIR, "extract_area.txt")
        if os.path.exists(area_f):
            try:
                os.remove(area_f)
            except OSError:
                pass

    todo = list(all_indices)
    if not args.redo:
        done_already = [n for n in all_indices if mj.step_complete(n)]
        if done_already:
            todo = [n for n in all_indices if n not in set(done_already)]
            print("断点续跑: %d 个时刻已完成，跳过；本次要跑 %d 个"
                  % (len(done_already), len(todo)))

    print("=" * 66)
    print("RUN_MODE=%s   共 %d 个时刻，本次跑 %d 个"
          % (mode, len(all_indices), len(todo)))
    print("每个时刻单独起一个 Fluent 进程（避开连续 read-case 的 SIGSEGV）")
    print("Fluent: %s  -t%d" % (cfg.FLUENT_EXE, cfg.FLUENT_NPROC))
    print("=" * 66)
    if not todo:
        print("没有要跑的时刻，直接出报告即可。")
        merge_transcript(log_dir, all_indices)
        print("wrote %s" % mj.write_manifest(all_indices))
        return 0

    durations, failed, consec = [], [], 0
    t_start = time.time()

    for i, n in enumerate(todo, 1):
        eta = ""
        if durations:
            med = sorted(durations)[len(durations) // 2]
            eta = "  预计剩余 %s" % _fmt_dur(med * (len(todo) - i + 1))
        print("[%d/%d] 时刻 %05d  %s%s"
              % (i, len(todo), n,
                 datetime.datetime.now().strftime("%H:%M:%S"), eta))
        sys.stdout.flush()

        ok, dur, log = run_one(n, jou_dir, log_dir)
        if ok:
            durations.append(dur)
            consec = 0
            print("      OK   用时 %s" % _fmt_dur(dur))
            # 第一步成功后立刻验监测面 —— 别等跑完几小时才在报告里发现面是空的。
            # 实测教训：监测面位置配错时，iso-surface 切不到东西、面积为 0，
            # Fluent 照常写文件、每一步都"成功"，4.5 小时后报告才 FAIL。
            if len(durations) == 1:
                a = parse_report(os.path.join(
                    cfg.WORK_DIR, mj.RAW_DIRNAME, "area_%05d.txt" % n))                     if cfg.per_step_cas() else                     parse_report(os.path.join(cfg.WORK_DIR, "extract_area.txt"))
                bad = None
                if not a:
                    bad = ("监测面面积 = 0（或没量到）—— %s=%g 这个位置切不到 zone '%s'"
                           % (cfg.MONITOR_AXIS, cfg.MONITOR_VALUE,
                              cfg.ZONES.get(cfg.MONITOR_RESTRICT_ZONE)))
                elif not (min(abs(a / cfg.AREA_HALF - 1), abs(a / cfg.AREA_FULL - 1))
                          <= cfg.AREA_CONTAM_TOL):
                    bad = ("监测面面积 %.6g m² 与半截面 %.4g / 整截面 %.4g 都差太远"
                           % (a, cfg.AREA_HALF, cfg.AREA_FULL))
                if bad:
                    print("")
                    print("=" * 66)
                    print("STOP: 第一步就发现监测面不对，立即中止（不浪费后面几小时）")
                    print("  %s" % bad)
                    print("")
                    print("  怎么定位置：跑 run_probe.bat，看 ENVIRONMENT.md 第 5 节")
                    print("  里油管 zone 的坐标范围，把 MONITOR_AXIS / MONITOR_VALUE")
                    print("  改成能穿过管子中段的那个坐标，再重跑。")
                    print("  （改完监测面位置后旧数据会自动作废重跑，不用手工清）")
                    print("=" * 66)
                    return 1
        else:
            failed.append(n)
            consec += 1
            print("      失败 用时 %s —— %s" % (_fmt_dur(dur), why_failed(log)))
            # SPEC §6：单个失败跳过继续，连续 MAX_CONSEC_FAIL 个失败即中止
            if consec >= cfg.MAX_CONSEC_FAIL:
                print("")
                print("=" * 66)
                print("STOP: 连续 %d 步失败，中止 (SPEC §6)。" % consec)
                print("最后一步的日志: %s" % log)
                print("已完成的步数全部保留，修好后重跑本脚本会自动接着来。")
                print("=" * 66)
                break
        sys.stdout.flush()

    merge_transcript(log_dir, all_indices)
    man = mj.write_manifest(all_indices)

    ok_n = sum(1 for n in all_indices if mj.step_complete(n))
    print("")
    print("=" * 66)
    print("提取结束  总耗时 %s" % _fmt_dur(time.time() - t_start))
    print("完成 %d / %d 个时刻" % (ok_n, len(all_indices)))
    if failed:
        print("本轮失败 %d 个: %s%s"
              % (len(failed), failed[:15], " …" if len(failed) > 15 else ""))
        print("重跑本脚本会只补这些缺口，不会重做已完成的。")
    print("manifest: %s" % man)
    print("=" * 66)
    return 0 if ok_n else 1


if __name__ == "__main__":
    sys.exit(main())
