# 累积规则与中间材料吸收（Roll-Up）
加工节点（country 属于 partners）逐个合并其子项 `(child, qty)`，令 `line_cost = qty * child.exw_cents`：
1. **子项已判定为本协定原产（child.orig=True）**：
   - 该子项对父节点的 CTC 视为原产材料（不进入父节点 `ctc_inputs`）。
   - 若本协定 `rollup=1`（允许吸收）：子项 100% 价值计入父节点 `in_vom += line_cost`（即使子项内部含非原产成分，也不再扣回）。
   - 若本协定 `rollup=0`（不吸收）：仅将子项的内部原产价值计入 `in_vom += qty * child.vom`，内部非原产价值仍计入 `in_vnm += qty * child.vnm`。
2. **子项判定为非原产（child.orig=False）**：
   - 若本协定 `mode=diagonal`（对角累积）：子项整件视为非原产，计入 `in_vnm += line_cost`，并将 `(child.hs_code, line_cost)` 加入父节点 `ctc_inputs`。
   - 若本协定 `mode=full`（完全累积）：允许穿透计入子项在缔约方内已积累的原产价值：`in_vom += qty * child.vom`，`in_vnm += qty * child.vnm`；同时将子项自身的 `non_orig_hs_costs` 各金额乘以 `qty` 后并入父节点 `ctc_inputs`。
加工节点向其上层传递的 `vom`、`vnm`、`non_orig_hs_costs` 分别为其计算得到的 `in_vom`、`in_vnm` 与 `ctc_inputs`。
