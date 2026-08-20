# -*- coding: utf-8 -*-
"""
Fluent 报告文本的容错解析器 —— report.py 与 make_journal.py 共用。

单独成一个模块，是为了让"怎么从 Fluent 报告里取数"只有一份实现。
这段逻辑是整条流水线的容错核心，复制两份迟早会漂移。
（SPEC §2 的文件树里没列这个文件；这是唯一的新增模块，理由如上。）

Fluent 报告的实际长相（本机 2024 R2 实测，逐字段核对）：

    "Surface Integral Report"
               Area-Weighted Average
                          X Velocity                [m/s]
    -------------------------------- --------------------
                       relay-monitor                    0

    "Volume Integral Report"
                        Total Volume                [m^3]
    -------------------------------- --------------------
                   fluid_dy_fluid_dy          0.027423753
                    ---------------- --------------------
                                 Net          0.027423753
"""

import os
import re

# Fluent 会写 1.23e-05，也可能写 1.23d-05（老式 Fortran 风格）
NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eEdD][-+]?\d+)?"
_ROW = re.compile(r"^\s*(\S.*?)\s+(" + NUM + r")\s*$")


def to_float(tok):
    try:
        return float(tok.replace("d", "e").replace("D", "e"))
    except (ValueError, AttributeError):
        return None


def parse_report(path):
    """取出一个 Fluent 报告 txt 的数值。

    策略（按 SPEC §6 "按数字行提取"）：
      1. 只认"标签 + 行尾数字"的行，跳过表头/单位行/分隔线；
      2. 有 Net 行以 Net 为准（volume-integrals 和 fluxes 都带 Net）；
      3. 否则取最后一条数据行（surface-integrals 单面只有一行）。
    解析不出来返回 None —— 调用方负责记日志并跳过，绝不猜值 (SPEC §6)。
    """
    try:
        with open(path, "r", encoding="latin-1") as f:
            text = f.read()
    except OSError:
        return None

    net = None
    last = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or set(stripped) <= set("- "):
            continue
        m = _ROW.match(line)
        if not m:
            continue
        label = m.group(1).strip()
        val = to_float(m.group(2))
        if val is None:
            continue
        if label.lower() == "net":
            net = val
        else:
            last = val
    return net if net is not None else last


def parse_flowtimes(transcript):
    """抓 ###FLOWTIME### 哨兵，做时间轴交叉核对 (SPEC §6)。"""
    out = {}
    if not transcript or not os.path.exists(transcript):
        return out
    rx = re.compile(r"###FLOWTIME###\s+(\d+)\s+(" + NUM + r")")
    with open(transcript, "r", encoding="latin-1") as f:
        for line in f:
            m = rx.search(line)
            if m:
                v = to_float(m.group(2))
                if v is not None:
                    out[int(m.group(1))] = v
    return out


def parse_domain_extents(transcript):
    """从 /mesh/check 的输出里抓 Domain Extents -> {'x': (min,max), ...}。"""
    out = {}
    if not transcript or not os.path.exists(transcript):
        return out
    rx = re.compile(r"([xyz])-coordinate:\s*min\s*\(m\)\s*=\s*(" + NUM +
                    r")\s*,\s*max\s*\(m\)\s*=\s*(" + NUM + r")")
    with open(transcript, "r", encoding="latin-1") as f:
        for line in f:
            m = rx.search(line)
            if m:
                lo, hi = to_float(m.group(2)), to_float(m.group(3))
                if lo is not None and hi is not None:
                    out[m.group(1)] = (lo, hi)
    return out


def parse_zone_table(transcript):
    """从 list-zones 的输出里抓 (id, name, type, kind)。"""
    rows = []
    if not transcript or not os.path.exists(transcript):
        return rows
    rx = re.compile(r"^\s*(\d+)\s+(\S+)\s+(\S+)\s+(?:(\S+)\s+)?(cell|face)\s*$")
    with open(transcript, "r", encoding="latin-1") as f:
        for line in f:
            m = rx.match(line)
            if m:
                rows.append(dict(id=int(m.group(1)), name=m.group(2),
                                 type=m.group(3), kind=m.group(5)))
    return rows
