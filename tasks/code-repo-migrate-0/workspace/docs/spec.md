# 配置迁移器规格

1. 多跳路径规划：`plan_path(registry, current_ver, target_ver)` 必须沿已注册步骤规划从 `current_ver` 到 `target_ver` 的完整多跳路径；
   若 `current_ver == target_ver` 返回空列表；若路径缺失（无法到达目标版本）抛出 `MigrationPathError`。
2. Dry-Run 零副作用：`Migrator.migrate_file(path, target_ver, dry_run=True)` 只在内存执行迁移并返回结果字典，
   绝不得改动磁盘上的原文件。
3. 规范哈希与失败回滚：`canonical_checksum(obj)` 必须对键顺序无关（`sort_keys=True`）；
   若多跳迁移中途某步抛出异常，必须保证磁盘原文件内容完整保留（与迁移前字节一致）并向上抛出异常。
