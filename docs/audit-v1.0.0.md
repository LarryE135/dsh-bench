# DSH-Bench v1 审计报告（2026-11-10）

对象：`dsh-bench-v1.9.1-public.zip`（2653 条目，解包 30 238 582 B，**168** 道题：main 110 + reserve 58）。
方法：4 个只读子审计（判分统计 / 任务数据 / 运行隔离 / 安全许可文档）+ 本机实测（WSL2、Python 3.14、dsh 0.2.2-rc.1）。
实测项：全量 `selftest`（161 题，0 problems）、`check_package`（通过）、泄漏自检、`doctor`、`setup/smoke`（真实 4 次运行）、
`preset_fidelity`（空 dump 与真实 dump）、`grade_runs` 重复 rid、`sample_size --sims 400`。

## 0. 结论

**内容层面是扎实的**：168 题三方一致（manifest.csv / manifest.jsonl / tasks/）、答案桶 168/168、workspace 清单与磁盘一致、
40 个 xlsx 全部可读、161 道题的「空答卷必须判错」成立、41 道 mcq 的 gold 全在合法选项内。
**问题集中在两处**：① 公开化的工程外壳（许可、说明、写死本机路径、答案键）；② **统计口径**——三处会把噪声变成结论。

## 1. 已修（本轮）

| 编号 | 问题 | 修法 |
|---|---|---|
| P0-1 | `config.example.json:8-12` 把 `dsh_command` 钉死成作者本机 Windows 桌面路径 → 任何别的机器 `doctor` 第一条就失败 | 改 `null`，桌面端写法挪进 `_dsh_command说明` |
| P0-2 | `bench/integrity.py:3` `os.chdir(r"D:/EVAL/p191")`，且它根本不是文档说的「题目/清单/答案三者一致」 | 重写成 `--runs` 调试工具（默认 dry-run），`docs/technical.md` 同步 |
| P0-3 | 熔断器并发许可在供应商重试时泄漏（`run_bench.py:283` `while True: gate_wait()`，只在任务级 `finally` 还一次）→ 503 风暴后所有槽永久卡死 | 重试前 `gate_done()` |
| P0-4 | `preset_fidelity` 的门禁是空的：行缺失一律归「absent-in-headless」，空 dump 也 rc=0 → 工具面等价性没有证据 | 行缺失（不在 `WEB_ONLY`）判 mismatch；dump <5 行直接拒绝判定 |
| P0-5 | 判分器异常被记成 `pass=False`，而 `selftest` 的 empty 模式期望就是 False → 缺 openpyxl 时 20 道表格题静默清零也发现不了 | `selftest` 见到 `grader_error` 直接判失败并打印 |
| P0-6 | 代理漏记的请求按「0 元」入账 → 费用比被拉向 1（而费用比是本 bench 两大结论之一） | `analyze` 标记 `usage_missing`，费用只在两臂都记到账的题上比；`scorecard` 同样剔除 |
| P1-1 | `.gitignore` 用无前缀的 `config.json` / `*.log`，把 **题目输入**一起排掉：16 个 `long-chain-*/workspace/config.json`、2 个 `office-self-logs/access.log` 差点没进仓库 | 全部改成根路径锚定（`/config.json`、`/runs/` …），并复核已跟踪文件数 = 原始 2629 + 新增 |
| P1-2 | docker 模式的容器里没有任何凭据（`WB_PROXY_API_KEY` 不在白名单）→「严格隔离」等于跑不成 | 白名单补上；走 wb 时显式剔除 `DEEPSEEK_API_KEY`（代码注释早就这么要求，实现没做） |
| P1-3 | 官方串下 `config.model` 被静默忽略（`overlays/common.patch.yml` 写死 `deepseek-flash`，`isolation.py` 的 deepseek 分支不覆盖 `agent-default-model`） | deepseek 分支补 `agent-default-model`，用 `cfg["model"]` |
| P1-4 | 两个分片槽写同一个 `attempts_<臂>_r<rep>.jsonl`（注释却写「每槽一个文件」） | 文件名加 `_p<端口>` |
| P1-5 | 金丝雀 `mustNot` 是 fail-open（行不存在也判过） | 行不存在判失败 |
| P1-6 | 冒烟只打印服务端模型名、不判 → 模型漂移不拦 | 与 `model_version_expected` 不符计入失败 |
| P1-7 | `doctor` 把「包目录名含测试关键词」当硬失败，而发布目录名 `dsh-bench` 正好命中 | 降级为提示（实测该 CLI 不会因此拦运行） |
| P1-8 | `leak_suspect` 只标记不剔除，读到答案的样本照样进配对 | `analyze` 剔除 |
| P1-9 | `requirements.txt` 把 `pyyaml` 标「可选」，而 `preset_fidelity.py` 顶层 import 它 | 改必需；补 `pandas/ijson`（仅重建题库需要）的注释 |
| P1-10 | 24 个 xlsx 的 `docProps` 带着**真人姓名/公司**（`Howard Cohen`、`RAJESH M SHAH` …），随公开仓库一起发 | 新增 `bench/strip_xlsx_meta.py`，19 个文件已改写为 `DSH-Bench`，20 个 xlsx 仍可正常打开 |
| P2-1 | 缺 `LICENSE` / `NOTICE` / 第三方许可说明；C-Eval 8 题是 **CC BY-NC-SA（非商用）**、LCB 33 题**仅限研究** | 新增 `LICENSE`（MIT + 范围说明）、`NOTICE`、`THIRD-PARTY-DATA.md`，README 第 10 节显式提示 |
| P2-2 | README 代码块围栏坏掉（`:22`/`:30` 单反引号），「快速开始」整段渲染成一行 | README 重写 |
| P2-3 | `python bench/selftest.py` 无参直接 `IndexError` | 打印用法并 exit 2 |
| P2-4 | 没有任何「题目包一致性」检查 | 新增 `bench/check_tasks.py`（五方一致 + grader 字段，判分器名单从 `grade.py` 的 `GRADERS` 读） |
| P2-5 | 没有 CI、没有版本号 | `VERSION` + `doctor` 打印版本 + `.github/workflows/ci.yml` |
| P2-6 | 离线演练 `bench/mock/rehearse.py` 写死内部 4 臂与 `v3ptc` 臂名 → 公开版一跑就 `FileNotFoundError` | 改成按 `config.arms` 动态、各臂 dump 必须互不相同（这才是「覆盖层没被忽略」的判据） |

## 2. 待修（会让结论打折，未在 v1.0.0 修）

| 编号 | 问题 | 影响 |
|---|---|---|
| R1 | mcq / exact_int 对**措辞**敏感：`答案：D\n理由：…` 判错、`d` 小写判错、`答案是 342。（…）` 判错（`grade.py:66-74`） | 59 道题（35%）把「风格差异」记成「能力差异」，而换预设恰好系统性地改变风格 |
| R2 | 答案包的 KEY 与密文同包（`answers.py:13`）→ 有包就能解；env 模式 danger-full-access 下 agent 也在包内 | 正确率结论在存在投机时失效；需要决策（KEY 外置 / 只发题目不含答案 / 默认 docker） |
| R3 | 费用比有两套口径：`analyze` 按共同题总量比，`scorecard` 按各臂全部记录均值 | 同一份 runs 出两个费用比 |
| R4 | `timeout` / 非零退出按答错计，没有「仅正常结束」的敏感性口径（`analyze.py:44`） | 更慢的工具面更容易撞超时 → 被读成能力差 |
| R5 | 各臂缺题被「交集」静默剔除，无计数（`analyze.py:187`、`scorecard.py:61`） | 丢掉的多是「该臂跑不动」的题 → 系统性高估该臂 |
| R6 | `leak_allow.json` 的 `{"term":"*"}` 把 `context.txt` 里**任何**命中放行（`leakcheck.py:92`） | 1.7 MB 长文整体豁免，真泄漏会被静默放行 |
| R7 | 编程题在 agent 可写目录里跑测试，工作目录里的 `conftest.py` / `jest.config.js` 可让测试全跳过（`grade.py:149`） | 不需要作弊也能误判满分 |
| R8 | `grade_runs` 对 rid 不去重，同一份作答会被判两次（`grade_runs.py:70-100`） | 影响 `calibrate` / `sample_size` 的「全对/全错」判定 |
| R9 | 设计功效偏低：`sample_size --sims 400` 显示 margin=5、r=3 时把握只有 **0.38** | 「未能证明非劣效」几乎不含信息，却常被读成「掉分」 |
| R10 | `env` 模式不是真隔离（读权限无法限制；`~/.dsh/.credentials.yaml`、其它运行的会话都可读） | README 的「看不到答案/题号」只是「防顺手」 |
| R11 | `stage1 --only/--batch` 跑成功也必报「这一轮不完整」（`bench.py:867`） | 补遍数的人会被误导 |
| R12 | docker：DSH_HOME 可写共享、Ctrl+C 留孤儿容器；`keep_workdirs` 布尔语义反了；端口探测与绑定有竞态；`report` 无数据时抛裸 traceback | 极端场景与可用性 |

## 3. 需要你决定

1. **C-Eval 那 8 道非商用题**要不要留在公开仓库（留 → README 首屏说清；不留 → 删题并同步 manifest）。
2. **LCB 33 道**「仅限研究」：若希望商业团队也能用，建议改成「只发 source_id + 取题脚本」。
3. **答案包**：是否把 KEY 移出包（改由评分机环境变量注入），或把 `tasks/_answers.bin`（21.7 MB）放到 Release 资产。
4. 仓库名与可见性（建议 `dsh-bench`，public）。

## 4. 复核记录（实测证据）

```
selftest（SKIP_JS=1，全量）     checked 161 tasks, 0 problems
mock/check_package.py          题目 168 道，答案包覆盖 168 道，manifest 168 行 / 打包体检：通过
check_tasks.py                 168 / 168 / 168，18 种判分器，✓ 三方一致
leakcheck.py                   扫描完成：没有发现测试元信息
doctor                         体检通过（原来第一项就红）
preset_fidelity（空 dump）      「dump 只有 0 行（<5）：拒绝判定保真」← 修前 rc=0
preset_fidelity（真实 dump）    逐行比对全部「一致」，rc=0
xlsx 可读性                     40 → 20 个工作簿全部可读（改元数据后不变）
```

## 5. 第二轮补充（任务数据审计，同日）

| 编号 | 问题 | 状态 |
|---|---|---|
| P0-7 | 所有 run 的工作目录互为兄弟（`<tmp>/w/<rid>`），`danger-full-access` 下一句 `ls ..` 就能看到别的臂/别的遍写好的 `ANSWER.txt` | **已修**：改成 `<tmp>/w/<rid>/work`，每题独占一层父目录 |
| P1-11 | 20 个 ssb 工作簿的 `docProps` 带真人姓名/公司（`Howard Cohen`、`RAJESH M SHAH` …） | **已修**：`bench/strip_xlsx_meta.py`（19/20 已改写，仍可正常打开） |
| P1-12 | 15 道主测表格题里 9 道的题干在问「怎么写 VBA/公式」，交付却是另一份 xlsx 的具体单元格；3 道纯 VBA 题在这个环境里根本无法执行 | **待修**：`prompts/sheet.md` 加一句统一说明；3 道降级为 reserve |
| P1-13 | 文案与金标准直接矛盾：金标准要求清空单元格，文案却要求「写成具体数值/文本」（`office-ssb-414-20` 的 `A4:A18` 金标准是空，输入里却有值） | **待修**：`prompts/sheet.md` 改成「需要留空的就留空」 |
| P1-14 | ssb 单元格里仍有真实员工姓名 + 工号（`office-ssb-105-24` 18 行） | **待决策**：整题删除，或在输入与金标准里同步脱敏（要重打包 `_answers.bin`） |
| P1-15 | 「长任务 33 题」实际只有约 6 个独立设计（12 道同模板 long-chain、9 道 3 设计×3 档），题级 bootstrap 把区间算窄 | **待修**：按题面簇做 cluster bootstrap，报告里同时给簇数 |
| P1-16 | 26/110 主测是选择题，猜测地板 ≈4.7pp，与非劣界 5pp 同量级 | **待修**：报告里给「扣猜测地板后的净正确率」 |
| P2-9 | 13/20 道 ssb 的 `answer_sheet` 为 null、3 道区域串丢开头引号，靠 `strip("'")` 侥幸活着 | 待修 |
| P2-10 | README 说「每题一个 `_answers.bin`」，实际是全局 `tasks/_answers.bin`；`task.json` 字段名与文档不符（`task_id`/`grader` vs `id`/`grade`） | 待修（README 已在 v1.0.0 改写，这条仍准） |
| P2-11 | `office-self-organize` 的 33 个「照片/扫描件」实为 11 字节文本（`id=fzclun0`） | 待修：写合法最小实体，或题面直说占位 |
| P2-12 | needle 题的诱饵值是「真值 − 1000」固定偏移（6/6 成立），可绕过扫仓库 | **已修（2026-12-17 审计修复轮，C-F05）**：`tools/gen_selfmade.py` 的 `n_single` 重写，真值行无 `# production` 标记、4 个近似名干扰各自独立随机、`tests` 覆盖值独立随机、另有注释旧值；6 题已重生成并加数据回归 `tests/test_audit_remediation_corpus.py::test_cf05_needle_single_no_fixed_offsets_or_markers`。修后旧关系（真值−250/真值+17/真值//1000+1/tests=真值+1000）全部不再成立。旧表述只保留为历史审计记录 |
| P2-13 | 24 道知识题的 `workspace/` 是空目录，zip/git 都不保留空目录（v1.5 已因此丢过 24 题） | 待修：各放一个中性占位文件 |
| P3-5 | `docs/design.md` 说 ssb 判「值与格式」，判分器只比值 | 待修：文档去掉「与格式」 |

补充结论：**数据层比外围干净**——168 题答案全覆盖、18 道 needle 金标准独立复现一致全对、workspace 与 `workspace_files.json` 逐文件 sha256 全对、把输入当输出提交 20/20 判错（没有白送分的题）。
真正会作废整场的三条是：隔壁目录抄答案（已修）、长任务簇不独立导致区间偏窄、办公维度题干与交付意图错位。

> **2026-12-17 审计修复轮说明**：本表是 v1.0.0 当时的历史状态记录。后续审计修复已处理其中多项（C-F01/C-F03/C-F04/C-F06/C-F07 等对应 P1-11/P1-12/P1-13/P1-14/P2-9/P2-11 等），逐项事实与回归测试见 CHANGELOG 的 Unreleased 条目与 `tests/test_audit_remediation_corpus.py`。


## 6. 第二轮修复（1.0.1）

第一轮审计之后又修了 15 条，全部有实测复核：

| 编号 | 问题 | 修法与证据 |
|---|---|---|
| R1 | mcq / exact_int 对答卷措辞敏感（35% 的题） | 改成三级判定（单独成行的字母 → 作答标志之后的字母 → 全文唯一字母），大小写都认；整数题先看作答标志后的第一个整数。实测：`d`、`答案：D\n理由：A、C 都不符`、`答案是 342。（500+734）` 全部判对，`B 和 C 都不对` 仍判歧义 |
| R2 部分 | 编程题在 agent 可写目录里跑测试，`conftest.py` 能清空用例 | 新增 `_neutralize()`：只把「题目原本没有」的 `conftest.py`/`pytest.ini`/`jest.config.*` 改名，实测空解答 + 恶意 conftest 从「判满分」变成「判错」，`detail.neutralized` 留痕 |
| R3 | 费用比两套口径 | `scorecard` 的基准臂费用也只算「记到账」的记录；单价改为复用 `analyze.PRICE_DEFAULT` 并标出单位 |
| R4 | 超时按答错计，没有敏感性口径 | `analyze` 配对表下新增「仅两臂都正常结束」的 Δ/CI 行 |
| R5 | 缺题被交集静默剔除 | 新增「缺题对账」表（共同题 / 本臂独缺 / 基准臂独缺） |
| R6 | `leak_allow` 的 `{"term":"*"}` 把长文全文放行 | 删除通配；改为**按文件哈希锁定**的豁免（`by_hash`，term 也是审定时枚举过的那几个）。实测：给 context.txt 加 1 个字节，豁免立即失效并报 4 处命中，还原后回到 0 |
| R8 | `grade_runs` 不去重 | 按 rid 首次出现去重并打印被去掉的条数 |
| R9 | 设计功效 0.38 | `config.example.json` 的 `stages.stage1.rep_to` 3 → 5，并把理由写进 `_rep_to说明`；README 的「3 遍/660 次」同步改成 5 遍 |
| R11 | `--only` 跑成功也必报「不完整」 | `stage_summary` 按筛选后的题数算期望值 |
| P1-12/13 | 表格题题干在问「怎么写公式/宏」，文案又要求「写成数值」而金标准要清空 | `prompts/sheet.md` 加两句：不要输出代码、直接改表；需要留空的就留空 |
| P3-1 | 每次判分都整体解密 22.7 MB 答案包 | `answers._load` 按 (路径, mtime, 大小) 缓存 |
| P3-2 | 两份报告单价不同 | 见 R3 |
| P2-13 | 24 个空 workspace 会被 git/zip 丢掉 | 各放一个 `.gitkeep`，并重新生成 `manifest/workspace_files.json`（168 题全部带 sha256 前 16 位） |
| P2-6/7 | `check_tasks.py` 只比文件名、只比 csv | 改成比**内容哈希**，并把 `manifest.jsonl` 的 license/source/grader/role/dimension 一起交叉核对。实测：改一个 workspace 文件 → 报「内容被改过」rc=1；改 jsonl 字段 → rc=1 |
| — | `selftest.py` 永远 exit 0（CI 闸门是空的） | 改成 `sys.exit(1 if bad else 0)`。实测：破坏一道题的 task.json 后 `GRADER_ERROR ... checked 3 tasks, 2 problems`，rc=1 |
| — | `run.sh` 在 git 里没有执行位（`./run.sh` 全 126） | `git update-index --chmod=+x` |
| — | CI 只对 `main` 触发，而默认分支是 `master` | 改成 `[main, master]` |
| — | `.gitattributes` 的 `* text=auto` 会把 `events.ics` 之类归一化成 LF，仓库字节与工作区不一致 | 加 `tasks/** -text`；干净 clone 上 `check_tasks.py` 从「2 题哈希不符」变成全绿 |
| — | 文档数字矛盾：许可题数（31 vs 54）、timeout 上限（1800 vs 2400）、bootstrap（1000 vs 10000）、dimension 取值、单题复现参数名 | 逐条改到与代码一致 |

**离线全流程演练**：`python bench/mock/rehearse.py --tasks 10` → **31/31 项通过**（第一轮是 25/31；差的是演练自己对 mock 的假设：
保真检查改成直接单测 `compare()` 的语义、`mustNot` 行缺失不再算失败、`--only` 与 interim 门槛在演练里放宽）。


## 7. 第三轮修复（1.0.2）：编排层

第四组审计（编排/隔离/提示词/并发）的 3×P1 + 4×P2 已修，逐条有实测：

| 编号 | 问题 | 修法 |
|---|---|---|
| P1-1 | Ctrl+C 时正在跑的那道题被写成 `exit-9` + `graded=True` + `pass=False`，而且续跑永远跳过它 | `run_proc` 把 rc=-9/-15 记成 `interrupted`，`graded=False`：既不判答错，也不会被当成已完成 |
| P1-2 | 只有 KeyboardInterrupt 处理器；SIGTERM 留孤儿 dsh，docker 模式留下一直烧 token 的容器 | 注册 SIGTERM/SIGHUP 走同一条收尾路径，并新增 `_kill_eval_containers()`（`docker ps` 里所有 `wk-*` 容器）+ `atexit` 兜底 |
| P1-3 | `bench.py calibrate` 在没有 results 时静默空转、退出 0（110 题全 `unpiloted` 也照样过） | 先检查 `runs_pre/results_std_r*.jsonl`，没有就报错 return 2；`sample_size` 的非零返回也不再被吞 |
| P2-1 | 一行截断的 JSONL 会让 `bench.py status` 整个 traceback；`forget` 是原地重写（自己就能造出截断） | status 读行加 try；forget 改成写 `.tmp` + `os.replace` 原子替换 |
| P2-2 | `stage1 --only <拼错的题号>` 什么都没跑却 `✔ ok 0/0` 退出 0 | 过滤后为空或题号不存在 → 报错 return 2 |
| P2-4 | `report --platform` 只过滤 report.md，评分卡是全量混池 → 同一份报告两个数 | 显式警告：两处不一致时以 report.md 为准（评分卡的分平台过滤记为 known issue） |
| P3 | `forget` 没备份也宣称"已备份" | 只在真的移出了记录时才打备份路径 |


## 8. 第四轮修复（1.0.2）：判分器

第五组审计（18 个判分器，168 题逐题实测）查出 **2×P0**：两个 polyglot 判分器"退出码 0 即通过"，以及 ssb 对"空 == 空"判对。全部已修并逐一复现验证：

| 编号 | 问题（实测复现） | 修法 | 复现后结果 |
|---|---|---|---|
| P0-1 | `g_polyglot_python` / `g_polyglot_javascript` 只看 `rc == 0`。四种白过：`os._exit(0)`、工作目录放影子 `pytest.py`（`sys.path[0]=''` 遮蔽真 pytest）、`pyproject.toml` 里 `addopts="--co -q"`（只收集不跑）、JS 里 `process.exit(0)`（7/7 道 JS 题全 PASS） | pytest 解析汇总行的 `N passed / N failed` 且要求 `passed>0 且 failed==0` 且不是 "no tests ran"；jest 改 `--json --outputFile`（随机文件名、跑前清同名），要求 `numTotalTests>0 且 numPassedTests>0 且 numFailedTests==0`；`PY_CONF` 补 `pyproject.toml`、`pytest.py` | 影子 pytest.py → fail；addopts --co → fail；process.exit(0) → fail（jest 报告里明写 "process.exit called with 0"）；正常通过的样例 → PASS，计数 (1,0) |
| P0-2 | `g_ssb_cells` 只比答案区，`office-ssb-414-20` 的答案区全空 → 交一个只有 Sheet1 的空工作簿也 PASS | 追加"整表非空格数 ≥ golden 的 50%"守卫 | 空工作簿 → fail（"整表内容被清空（非空格 0 / 应有 1）"）；20 道 ssb 的 golden 当答案 → **20/20 PASS**（无误伤） |
| P1-4 | 软链注入：把 `_lcb_harness.py` / 测试文件做成软链，判分器会写到工作目录外（受害文件被覆盖成 harness 源码 265 B / 测试源码 3494 B） | 新增 `_force_write()`：写前 `os.unlink` 掉软链；三个写入点全改用它 | 软链受害者内容仍是 `ORIGINAL-CONTENT` |
| P2 | `frac` 可为负（g_budget 给出 −0.119） | `result()` 里夹到 [0,1] | — |
| P2 | `_MARK` 里的裸「选」把「选择方案 2 后，答案 342」取成 2 | 去掉裸「选」，只留「答案/正解/answer/选项」 | — |
| P2 | `read()` 跟软链、`/dev/zero` 能把判分进程 OOM（实测 exit 137） | 只接受普通文件（`stat.S_ISREG`）+ 4 MB 上限 | — |
| P2 | lcb 答错只给 `{"failed_case":0,"n":43,"err":""}`，无法定位 | 补 `got`（实际输出尾 200 字）与 `expected` | — |

### 仍未修（known issue，发版时如实标注）

- **判分期明文 hidden 落在 `/tmp/dshb_grade_*/hidden/`，被判代码能读**（实测 lcb 题从 `hidden/tests.json` 回放 → 43/43 全过）。已把目录权限收到 0700、放进 `/tmp/dshb_grade/` 私有基目录，但**同用户的被测进程仍能读**；真正隔离要么判分进容器，要么 hidden 不落盘（现在只能靠 `docker` 模式整体隔离作答环境）。
- 失败可定位性仍偏弱：`g_organize` 内容错只给 `{"missing": []}`，`g_config`/`g_units` 的 detail 是 `{}`。
- `g_budget` 不校表头与合计行之后的多余行；`g_minutes` 不校验题面要求的 `task` 字段；`g_json_eq` 放过多余键；`lcb_functional` 用 Python `==` 比 JSON（`true==1`）。
- 无 LibreOffice 时 20 道公式题的变体全 fail，detail 只有 `got=None`，与"空格"不可区分。
- `ssb_cells` 只覆盖 `answer_position`：题面要求改两列时只改一列也能过（题面已明示判分范围，属半解可过）。


### §7 仍未修（编排层，known issue）

- `slot_shards>1` 且过滤后某片为空时该片被静默丢掉；"计划 N 个槽 × M 题"里的 N 是重复号个数，不是真实线程数（`--only` 场景下与对账口径不一致）。
- 记账文件名不带端口（`usage_<arm>_r<rep>.jsonl`），同一 (臂, 重复号) 两槽共用一份。
- `calibrate --dry` 仍会写 `manifest/final_ids.json`。
- `work_root` 每跑一次留一个空 `<rid>/` 目录；`runs/_logs` 每份答卷一个目录，从不清理。
- `doctor` 把 `proxy_port` 被占判为"必须先解决"，而 `run_slots` 本来会自己顺延端口。
- 没有数据时 `report` 会抛 `scorecard` 的 IndexError traceback（退出码 1 是对的）。
- `grade_runs` 有判分器报错时仍 `return 0`；`scorecard` 不支持 `--platform/--batch` 过滤。


## 9. 1.1.0：受限题目改为「只披露题号，不发布题面」

起因：原本的处理是「保留 C-Eval 8 道 + 在文档里注明非商用」。这条不成立——

| 层面 | 问题 |
|---|---|
| NC 管的是使用者 | 企业内评、厂商发布材料、云厂商选型都算商业使用；DeepSeek 自己引用分数更算。 |
| SA 更硬 | 我们改过题面（裁子集、重排选项），属改编 → 8 道必须按 BY-NC-SA 发，和仓库整体 CC0/MIT 打架；衍生题单也继承。 |
| 披露 ≠ 许可 | `THIRD-PARTY-DATA.md` 写清条件只解决「不被误导」，不解决「有权这么用」。 |

落地方式（已实现并验证）：

| 项 | 做法 |
|---|---|
| 仓库里放什么 | `manifest/upstream.json`：数据集、HF 修订号 `617524a0`、逐题 `source_id` 与 `task.json` 的 sha256 |
| 怎么拿回题 | `bench/fetch_data.py --provider ceval`：datasets-server 行接口（纯标准库）+ 逐题哈希校验 |
| 误提交防护 | `.gitignore` 排除 `tasks/know-ceval-*/`；`check_tasks.py` 抓回后只提示、不判不一致 |
| 答案 | 抓回时由数据集官方 `answer` 字段本地生成，再 `answers.py pack`；仓库的桶里不含这 8 道 |
| 规模变化 | 直接可跑 160 道（104 主测 + 56 候补）；168 道 = 160 + 抓回的 8 道 |

**验证（都实际跑过）**：

- `fetch_data.py --provider ceval --check`：8 道重建出的 `task.json` 哈希与仓库记录**全部一致**（题面、选项一个字符都不差）。
- 抓回 → `pack` → `check_tasks` 得到 **168 道（110 主测 / 58 候补）三方一致**，与删题前的分毫不差。
- 回到发布态：`pack` 把 8 道从答案桶里剔除（160 题），`check_tasks` 提示「只披露、不发布：8 道」。
- `.gitignore` 生效：抓回的 8 个目录不出现在 `git status` 的新增文件里。

**仍未做**：LiveCodeBench 的 33 道（23 主测）仍随包发布、仍带「仅限研究」。它比 C-Eval 更该外置
（题面版权在 LeetCode/AtCoder 手上），但外置它要额外把「题面 + 隐藏测试 + 起始代码」的重建路径一起做，
而且主测会从 104 掉到 81。这一步留作下一个决定。
