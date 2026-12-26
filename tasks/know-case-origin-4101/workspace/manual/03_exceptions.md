# 微量容忍、微小加工与直接运输例外
1. **微量容忍（De Minimis）**：仅可豁免 CTC 未通过，**不能豁免 RVC 或微小加工限制**。当且仅当当前节点 2 位章号（hs_code 前 2 位）**不在排除章 `{50, 61}` 内**，且未通过税号改变的非原产投入合计满足 `failing * 10000 <= exw_cents * de_minimis_bps` 时，CTC 视为通过。
2. **微小加工（Minimal Operations）**：微小加工清单为 `repack`、`label`、`sort`、`dilute`、`simple_mix`。若一个加工节点**存在至少一个非原产子项**，且其 `procs` 列表中的**全部工序都属于微小加工清单**，则即使数值满足 CTC/RVC，该节点也**不能获得原产资格**（orig=False）。反之，若该节点的全部直接子项本身都已原产，微小加工不剥夺其原产资格。
3. **直接运输与转运（Direct Consignment）**：针对 shipments.csv 中的每一票货物，若 `transit_country` 不为 `-` 且不在某协定 `partners` 中，则仅当 `bonded_transit=1`（保税转运）时仍保留该协定资格；若 `bonded_transit=0` 则丧失该协定优惠资格。
