# RBAC 权限求值规格

1. 角色继承图：`RoleRegistry.expand(roles)` 返回给定角色及其所有直接/间接父角色集合，必须安全处理菱形继承与角色环，不能无限递归。
2. 资源前缀通配：`match_resource(pattern, resource)` 支持精确匹配、`*` 全匹配，以及分段通配：
   - 若 pattern 以 `:*` 结尾（如 `proj:*`），匹配 `proj:` 开头的任意资源；
   - 若 pattern 以 `/*` 结尾（如 `proj:1/*`），匹配 `proj:1` 本身或 `proj:1/...`；
   - 若 pattern 为 `proj:1*` 这种普通尾部 `*`，禁止跨分段误匹配更长编号：只允许匹配 `proj:1` 或后接 `/` / `:` 的子路径（`proj:1/doc`、`proj:1:meta` 匹配，`proj:10`、`proj:10/doc` 不匹配）。
3. 显式拒绝优先：`Evaluator.is_allowed(roles, action, resource)` 必须评估全部继承角色的规则；
   只要命中任意一条 `DENY` 即返回 `False`，否则命中至少一条 `ALLOW` 返回 `True`，均未命中返回 `False`。
