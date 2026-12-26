# 原产地判定基础准则
材料目录包含协定表 treaties.csv、特定原产地规则 psr.csv、节点表 nodes 与物料清单 bom（无环有向图）。所有金额单位为分，比例阈值为基点（bps，10000 bps = 100%）。
1. **原材料（kind=raw）**：当且仅当其 country 属于该协定 partners 且 wholly_obtained=1 时判定为原产（orig=True，VOM=exw_cents，VNM=0）；否则非原产（orig=False，VOM=0，VNM=exw_cents）。
2. **加工节点（kind=sub 或 prod）**：若其 country 不属于该协定 partners，一律判定为非原产（orig=False，VOM=0，VNM=exw_cents），其整件作为单条非原产投入（税号取该节点自身 hs_code）。
   若 country 属于 partners，令本国本地增值 `local_va = exw_cents - sum(qty * child.exw_cents)`，计入本节点 VOM；各子项投入按 `02_cumulation_rollup.md` 累计得本节点总投入 `in_vom` 与 `in_vnm`（恒满足 `in_vom + in_vnm = exw_cents`）及非原产投入清单 `ctc_inputs`。
3. **特定原产地规则（PSR）**：按 `(treaty, hs_code前4位)` 在 psr.csv 查找，找不到时回退到 `(treaty, *)`。全程采用精确整数交叉相乘比较，不得使用浮点近似：
   - **CTC（税则归类改变）**：`CC` 要求前 2 位不同，`CTH` 要求前 4 位不同，`CTSH` 要求前 6 位不同。检查 `ctc_inputs` 中所有与当前节点对应前缀相同的投入金额之和 `failing`；若 `failing == 0` 或满足 `03_exceptions.md` 的微量容忍，则 CTC 通过。
   - **RVC_BD（扣减法）**：`(exw_cents - in_vnm) * 10000 >= exw_cents * rvc_bps`。
   - **RVC_BU（累加法）**：`in_vom * 10000 >= exw_cents * rvc_bps`。
   - **CTC_AND_RVC_BD**：两者均须满足；**CTC_OR_RVC_BU**：满足其一即可。
