# 采购返利月结口径
orders 目录下各分片汇总同一批采购流水，完全相同的行可能重复导出，只计一次。
给定截止日 cutoff：仅保留 logged <= cutoff 的记录，按 order_id 取最大 rev，再剔除 status 为 void 的订单。修订版本可能修改供应商、金额或状态，均以所选版本为准。
按 (branch, quarter, vendor) 汇总有效订单的 amount_cents 得总额 G。返利采用超额累进分段计算，全部用整数分：
- 不超过 tier1_min 的部分返利为 0；
- 位于 (tier1_min, tier2_min] 的部分按 tier1_bps / 10000 计；
- 超过 tier2_min 的部分按 tier2_bps / 10000 计。
将两段分子相加后除以 10000，按精确四舍五入（恰好半向上，即 (分子 + 5000) // 10000）取整分，再以该供应商的 cap_cents 为上限（按每店、每季、每供应商独立封顶）。
各分公司本轮可用净预算 = budgets.csv 中的 base_budget + Q1 返利合计 + Q2 返利合计。
