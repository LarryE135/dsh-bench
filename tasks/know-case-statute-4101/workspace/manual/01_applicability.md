# 规范适用范围与攻击关系
本手册规定封闭世界合规推理规则。所有规则在 rules 分片中，显式废止记录在 overrides 分片中，待审案件在 cases.csv 中。
1. **规则适用条件**：对某案件 (jurisdiction, category, day, asof)，一条规则适用当且仅当：
   - 辖区匹配：规则 jurisdiction 为 `*`，或案件 jurisdiction 以规则 jurisdiction 为前缀；
   - 类别匹配：规则 category 为 `*`，或与案件 category 相同；
   - 有效期与发布日：eff_start <= day < eff_end 且 published <= asof。
2. **显式废止（overrides）**：仅筛选 posted <= asof 且 since <= day 的记录；对每一对 (attacker_rule, target_rule)，取 (posted, seq) 最大的最后一条。若其 mode 为 `defeat` 且双方均适用本案，则建立有向攻击 `attacker_rule -> target_rule`；若为 `revoke_defeat` 或任一方不适用，则不建攻击。
3. **冲突自动攻击**：对立结论对共三组：`approve <-> deny`、`exempt <-> restricted`、`fasttrack <-> audit`。若两条适用本案的规则导出互为对立的结论，比较其优先级元组 `(tier层级, 辖区具体度, 类别是否精确)`：
   - tier 层级：`statute`=3 > `regulation`=2 > `bulletin`=1；
   - 辖区具体度：`*` 记 0，其余记辖区代码字符长度（如 `N` 记 1，`NA` 记 2）；
   - 类别精确度：非 `*` 记 1，`*` 记 0。
   若一方元组严格大于另一方，则高优先级向低优先级建**单向攻击**；若完全相等，则双方建立**双向互攻**。
