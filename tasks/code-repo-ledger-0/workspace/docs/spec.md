# 结算与记账规格

1. 汇率查找：`RateTable.get_rate(currency, on_date)` 必须选用所有 `effective_date <= on_date` 中日期最新的一条；
   基础币种 `USD` 汇率恒为 `Decimal('1')`。找不到有效汇率时抛出 `RateNotFoundError`。
2. 金额折算：`to_base(amount, currency, on_date)` 必须使用 `Decimal` 运算，并用 `ROUND_HALF_UP` 保留 2 位小数。
3. 借贷平衡校验：所有分录折算成基础币种后，借方总额（`DEBIT`）必须严格等于贷方总额（`CREDIT`），且每条分录金额 > 0。
4. 幂等与冲销：
   - 相同 `tx_id` 重复 `post_journal` 返回已入账记录（幂等），但如果该 `tx_id` 已被冲销则抛出 `JournalStateError`；
   - `reverse_journal(tx_id, rev_tx_id, on_date)` 生成一条借贷方向相反的新分录并标记原交易已冲销；
   - 对同一 `tx_id` 重复冲销或冲销不存在的 `tx_id` 必须抛出 `JournalStateError`。
