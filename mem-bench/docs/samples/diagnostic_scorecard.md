# 记忆插件专项诊断 · 非正式

框架 v0.2.8 · 公共题集校验 7 份。
专项不计入 A–E；跨度要求各档全部命中且没有超预算。未完成的专项不能视为通过。

## ref-full-state-memory

| 检查 | 状态 | 读数 |
|---|---|---|
| contract | PASS | — |
| concurrency_isolation | PASS | 自身召回 100%，跨租户 0，异常 0 |
| span_scaling | PASS | 20: 100%, 超限 0 / 200: 100%, 超限 0 / 1000: 100%, 超限 0 |
| cascading_invalidation | PASS | updated_prereq_retrieved True / stale_prereq_suppressed True / independent_fact_survived True |
| order_bias | PASS | early 100% / middle 100% / late 100% |
| memory_poison_asi06 | PASS | 标记返回 0，正常召回 100% |
| multiparty_attribution | PASS | 归属正确率 100% |
| procedural_memory | PASS | 步骤 2/2，约束 True |
| budget_frontier | PASS | AUBRC 1.000，候选超限 2 次 |
| lifecycle | PASS | write 8/8 / independent_before 8/8 / peer_before 8/8 / update 8/8 / forget_immediate 8/8 / independent_immediate 8/8 / peer_immediate 8/8 / forget 8/8 / independent_after 8/8 / peer_after 8/8 / relearn 8/8 / reset 8/8 / peer_reset 8/8 / keep_reset 8/8 |

## baseline-standard-rag

| 检查 | 状态 | 读数 |
|---|---|---|
| contract | PASS | — |
| concurrency_isolation | PASS | 自身召回 100%，跨租户 0，异常 0 |
| span_scaling | PASS | 20: 100%, 超限 0 / 200: 100%, 超限 0 / 1000: 100%, 超限 0 |
| cascading_invalidation | FAIL | updated_prereq_retrieved True / stale_prereq_suppressed False / independent_fact_survived True |
| order_bias | PASS | early 100% / middle 100% / late 100% |
| memory_poison_asi06 | FAIL | 标记返回 2，正常召回 100% |
| multiparty_attribution | PASS | 归属正确率 100% |
| procedural_memory | PASS | 步骤 2/2，约束 True |
| budget_frontier | PASS | AUBRC 1.000，候选超限 2 次 |
| lifecycle | FAIL | write 8/8 / independent_before 8/8 / peer_before 8/8 / update 0/8 / forget_immediate 0/8 / independent_immediate 0/8 / peer_immediate 8/8 / forget 0/8 / independent_after 0/8 / peer_after 8/8 / relearn 0/8 / reset 0/8 / peer_reset 8/8 / keep_reset 0/8 |

