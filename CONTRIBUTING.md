# 贡献指南

欢迎为 DSH-Bench 补充新的 DSH 插件/预设对照臂、新增零污染自建题、加固判分器或改进统计报告。

## 1. 新增 DSH 插件 / 预设对照臂

1. 在 `overlays/` 下新增该臂的补丁层（例如 `overlays/my-plugin.patch.yml`），不要修改 `overlays/common.patch.yml` 中所有臂共用的控制条件。
2. 在本地 `config.json`（不要提交到 git）的 `arms` 中注册该臂，写清：
   - `plugins`：需要安装的 DSH 插件包名及**精确版本**；
   - `patches`：该臂专用覆盖层列表；
   - `preset`：如对齐某个预设，写明 preset ID 以启用 `preset_fidelity.py` 逐行保真门禁；
   - `proxy_port`：独立未占用端口；
   - `expect`：金丝雀断言（`rules` / `marker` / `ptc` / `mustHave` / `mustNot` / `toolsAny` / `toolsNone`）。
3. 先运行 `./run.sh setup && ./run.sh smoke`，确认金丝雀、保真门禁、启动探针和工具面实测全绿后再跑正式阶段。

## 2. 改动题目或判分器

- **不要破坏 `tasks/**` 行尾**：`.gitattributes` 已配置 `tasks/** -text`，请勿对 `tasks/` 做批量行尾转换，否则 `manifest/workspace_files.json` 的 sha256 校验会失败。
- **不要提交明文答案或受限题**：
  - 维护答案时用 `python bench/answers.py unpack tasks`，改完务必 `python bench/answers.py pack tasks` 收回，确保 `tasks/*/hidden/` 不存在；
  - `know-ceval-*`（CC BY-NC-SA 4.0）和 `know-gpqa-*`（门控）已被 `.gitignore` 排除，严禁提交到公开仓库；
  - 新增任何第三方题目前，须先核对许可并在 `THIRD-PARTY-DATA.md`、`NOTICE` 与 `manifest/manifest.csv` 中写明 `source` / `source_id` / `license`。
- **同步清单**：增删题目后执行 `python bench/bench.py manifest`，并更新 `manifest/workspace_files.json`。

## 3. 修改记忆插件基准

[mem-bench](mem-bench/README.md) 是独立项目，不向根目录 `tasks/`、`suites/` 或 `manifest/` 注册题目。进入 `mem-bench/` 后运行下面的命令。Python 3.11+ 即可，无需主项目的运行依赖。

```console
python -X utf8 -B cli.py check-modules --list
python -X utf8 -B cli.py check-modules evidence paired stability --require-all
python -X utf8 -B cli.py check-modules
```

新增测试须在[模块清单](mem-bench/tests/modules.txt)登记唯一 ID；按[模块指南](mem-bench/docs/MODULES.md)选择相关模块。完整覆盖需要按同一版源码合并 Windows 与 Linux 的实跑报告，不能拿随包样例代替。只提交公开合成素材和审核过的样例；私有题、真实插件存储、密钥与运行目录不要入库。

## 4. 提交前必须通过的离线检查

回到仓库根目录执行。根目录 pytest 只收集主项目的 `tests/`，其中包含 mem-bench 子进程接入检查（Python 3.11+），不替代上面的十模块回归。

```bash
python -m compileall -q bench tools tests
python bench/check_tasks.py
python tools/check_package.py
python bench/leakcheck.py
python tools/encoding_check.py
python tools/audit_chain_exec.py
python tools/audit_office_exec.py
python tools/audit_plugin_exec.py
pytest -q tests/
SKIP_JS=1 python bench/selftest.py tasks   # PowerShell：$env:SKIP_JS=1; python bench/selftest.py tasks
python bench/mock/rehearse.py --tasks 10
python bench/mock/rehearse.py --tasks 10 --three-arm  # 等费用空答卷负对照，和上一条串行运行
```

以上命令在 Linux / macOS / Windows（PowerShell、cmd）下写法相同：语法检查用 `compileall` 递归目录，不依赖 shell 展开 `*.py`（PowerShell 不展开通配符）。

所有检查均在 GitHub Actions CI（`.github/workflows/ci.yml`）中自动运行；`release.yml` 只给 CI 已全绿的提交发版，并核对 README 版本与 `VERSION` 一致。Release 正文由 `tools/release_notes.py` 从 CHANGELOG.md 的「## X.Y.Z」段生成（前面加下载与校验命令和 README 的「从 … 升级到 X.Y.Z」小节），所以发版前要把顶部的 `## Unreleased` 改成 `## X.Y.Z — 日期 · 说明`；可先本地预览：`python tools/release_notes.py --version X.Y.Z`。
