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
python -X utf8 -B tests/mutation_v26.py fast N20   # 评分权重变异回归：必须 KILLED（只在临时副本里改源码）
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
python bench/mock/rehearse.py --tasks 10 --three-arm   # 小样本快速回归：断言「样本不足，不下结论」
python bench/mock/rehearse.py --tasks 44 --three-arm   # 默认跨门槛端到端（36 题/32 簇）：正式「是」与空答卷「未能证明」，含 scorecard --adjust；和上一条串行运行
```

以上命令在 Linux / macOS / Windows（PowerShell、cmd）下写法相同：语法检查用 `compileall` 递归目录，不依赖 shell 展开 `*.py`（PowerShell 不展开通配符）。

## 验证精简发行包

先提交待发布改动。以下命令从同一 Git 提交构建完整包和两个精简包，以 1.6.0 为例。

```sh
python tools/pack_package.py --out dist/dsh-bench-v1.6.0.zip --sha256
python tools/check_package.py --zip dist/dsh-bench-v1.6.0.zip
python tools/pack_split.py --zip dist/dsh-bench-v1.6.0.zip
python tools/check_split.py dist
```

`pack_split.py` 按白名单派生测试包与评分包，并更新三份 ZIP 的校验清单。`check_split.py` 使用本地模拟服务，检查 4 题扩展到 8 题、独立选跑 v7 四题、续跑、导出、验卷和空答卷评分。CI 与发版工作流还会独立打包两次比对字节，构建 `docker/Grader.Dockerfile` 并以 `--docker` 在断网容器内走完演练。

CI 的 Python 3.12 打包任务会取回完整 Git 历史。`pytest -q tests/test_split_release.py -k legacy_split_release` 从 `v1.4.0`、`v1.4.1` 和 `v1.5.0` 三个标签构建完整包，用新旧工具分别拆分，逐字节对比生成的 ZIP，再运行各包自带的 `verify`。在解压目录或缺少对应标签的浅克隆中，相关用例会明确跳过。

CI 的 Python 3.12 任务还会用真实 DSH CLI 校验默认 Standard 预设，并检查计划预览和重复运行是否产生额外请求。本机已安装 DSH 0.2.2-rc.5 和 Docker 时，可按以下命令复验。模型请求只发往本地模拟服务。

```sh
docker build -f docker/Grader.Dockerfile -t localhost/dsh-grader:1 docker
python tools/check_split.py dist --dsh --docker
```

**CI 实际跑什么（`.github/workflows/ci.yml`）**：

- `package`（Ubuntu，Python 3.9/3.12 矩阵）：`compileall`、`check_package.py --versions-only`、`check_tasks.py`、`check_package.py`、`leakcheck.py`、`encoding_check.py` 与 `audit_*_exec.py`、`pytest -q tests/`；Python 3.12 额外实际执行两次 `tools/pack_package.py --sha256` 并用 `cmp`/`sha256sum -c`/`check_package.py --zip` 校验确定性与包结构（详见 `tests/test_audit_remediation_meta.py`）。
- `windows-compat`：默认编码下的 `compileall`、`check_tasks.py`、`encoding_check.py`、`pytest -q tests/`，以及 mem-lab 的非浏览器 Python/Node 协议与安全回归（显式设 `LAB_ALLOW_NO_CHROME=1`，跳过项会在日志显示，不是静默）。
- `rehearse`：`--tasks 10 --three-arm` 小样本回归（断言样本不足）与 `--tasks 44 --three-arm` 跨门槛端到端（36 题/32 簇，覆盖正式「是」路径、snapshot/`--baseline`、scorecard `--adjust holm/bonferroni`）。
- `selftest`：`SKIP_JS=1 python bench/selftest.py tasks` 并断言无参考解题数不超过 `SELFTEST_MAX_NO_ORACLE_SKIP_JS`。`selftest-js` 运行 mem-lab 含 headless Chrome 的完整回归（缺 Chrome 直接失败）、含 7 道 JS 题的全量 `selftest.py tasks` 和 JS 防作弊回归。它还强制运行 `tests/test_core_eligibility.py`，用 155 道候选题和 5 道诊断题的实际判分核对校准与正式报告。普通离线 pytest 缺少 Node 或 Jest 时跳过其中两项实判测试，不自动下载依赖。
- `mem-bench`（Ubuntu + Windows 矩阵）：`cd mem-bench && python -X utf8 -B cli.py check-modules` 全量十模块回归并核对 `state=complete`、`passed=true`、无 fail/error、各平台跳过不超过已知平台上限；`mem-bench-merge` 按测试 ID 严格合并两端报告（`--require-all`，fail/error/skip 必须为 0）。根 `pytest -q tests/` 里的 `tests/test_mem_bench.py::test_scoring_weight_mutation_n20_is_killed` 还会运行 mem-bench 自带 `mutation_v26.py fast N20`，确保评分权重被改错时回归失败。
- `docker-check`：用 `--build-arg DSH_VERSION=0.2.2-rc.5` 构建 `docker/Dockerfile`，在断网容器内核对 `dsh`、pytest/openpyxl、jest 实际版本。

**CI 不替代的本地/发布检查**：全量 `tests/mutation_v26.py full` 的所有变异、不同 zlib/基础镜像下的逐字节复现、真实 DSH/模型/在线服务联调不在 PR CI 中执行；`selftest` 的 `SKIP_JS=1` 与 Windows 上的平台跳过也不等于全平台全量。`release.yml` 只给 CI 已全绿的提交发版：它在 tag 源码上重新跑 mem-bench Ubuntu+Windows 全量矩阵并严格合并校验报告，重跑 `--versions-only --release`、版本/离线门禁，再实际打包两次比对确定性并解压复验。Release 正文由 `tools/release_notes.py` 从 CHANGELOG.md 的「## X.Y.Z」段生成（前面加下载与校验命令和 README 的「从 … 升级到 X.Y.Z」小节），所以发版前要把顶部的 `## Unreleased` 改成 `## X.Y.Z — 日期 · 说明`；可先本地预览：`python tools/release_notes.py --version X.Y.Z`。
