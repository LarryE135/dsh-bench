规则对 site 和 product 分别精确匹配，* 匹配全部。有效期 start <= day < end，使用业务日 day。
只看 state 为 live 的正式公告，且 published 不晚于 day。有效规则按 published 最新优先，再按 rank 大者优先，仍平则取 id 最小。
无匹配送 review，无引用。