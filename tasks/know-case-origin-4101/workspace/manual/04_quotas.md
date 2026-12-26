# 关税配额（TRQ）与整批最优申报
每票货物可申报至其有资格的任一协定（税率取 tariffs.csv 中 `(treaty, 产品hs前2位)` 的 `pref_bps`），或申报为 `"MFN"`（税率取本票 `mfn_bps`，无配额限制）。
单票税额（整数分）= `(customs_value_cents * rate_bps + 5000) // 10000`。
各协定名下全部申报货物的 `qty` 之和不得超过 quotas.csv 中的 `trq_units`。整批货物的优化目标依次为：
1. 全部货物总关税 `total_duty` 最小；
2. 申报为 `"MFN"` 的货物票数最少；
3. 按 `shipment_id` 升序排列的申报方案列表（每项为协定名或 `"MFN"`）字典序最小。
