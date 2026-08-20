结构侧数据放这里（SPEC §9 的降级接口）
=====================================

把 Mechanical 导出的结构结果 CSV 放进本目录，report.py 会自动读取并画图 4
（绕组轴向位移三线图 + 上下压板支反力 + 与流体压力的相位对照）。

列头必须是这一行，顺序一致：

    t_ms,uz_top,uz_bottom,uz_mid,Fz_react_top,Fz_react_bottom

单位：t_ms 毫秒，uz_* 毫米，Fz_* 牛顿。

导出步骤（Mechanical）：
  1. 对顶饼 / 底饼 / 中部饼各插一个 Directional Deformation (Z Axis) 探针
  2. 对上下压板固定面各插一个 Force Reaction 探针
  3. 每个探针右键 -> Export Text File
  4. 合并成一个 CSV，表头改成上面那一行

本目录为空时，报告会跳过图 4，并在"没有生成的图"那一节写明原因 —— 不是出错。

注意：make_fake_data.py 生成的 structure_SYNTHETIC_DEMO.csv 是**合成演示数据**，
首行带 "# SYNTHETIC-DEMO-DATA" 标记。真实运行时 report.py 会拒绝使用它并报警，
不会让假数据混进报告。
