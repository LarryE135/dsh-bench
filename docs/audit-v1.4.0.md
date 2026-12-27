# DSH-Bench v1.4.0 审计复核

复核基线为 [052fc03](https://github.com/LarryE135/dsh-bench/tree/052fc03dbab1fa9d6246b5ae21d8fbc32e1bc403)。本次收到审计报告正文，未收到其中链接的复现脚本和原始日志。下表记录独立核对源码、构造反例和运行回归所得的结论。修订只涉及 DSH-Bench 的运行、评分和报告流程，保留原题单与随包的 224 道题。

20 项中，19 项有对应的实现问题或条件性风险，包含外部套件加固项。M1-03 在原版正式命令入口未复现。各项均有代码修订或防御性检查。下述行为适用于本次修订后的源码，已发布的 v1.4.0 附件保持原样。

## 逐项结论

| 编号 | 核对结果 | 处理与验证 |
|---|---|---|
| M2-01 | 已复现，7 道 JS 题全部被预检拦截 | 仅允许运行器新建、指向本次依赖副本且指纹未变的根级 `node_modules` 链接。7 题均通过实际 Jest 启动检查，错误目标仍被拦截。 |
| M1-01 | 已复现，模拟启动器退出后，子进程仍能写文件，存在串账风险 | Windows 在进程开始执行前加入 Job Object，POSIX 收尾时终止并检查独立进程组。代理为每份答卷分配独立路径，旧路径在换题后被拒绝，已接收请求保留原标签。 |
| M1-02 | 已复现，启动器缺失会错记为归档失败 | 确认尚未启动时记 `crash`，修复启动器后可在同一账本续跑。已有作答或第二阶段启动失败仍保守处理。 |
| M1-03 | 正式入口未复现 | 原版在空待答集合时已跳过执行。补齐内部入口对预算和空集合的检查。将周期设为 1 秒，验证零新增续跑不会创建探测器或发起额外请求。 |
| M2-02 | 已确认，可写挂载范围过大，未绑定实验与通行证 | 只接受 `profile-ro` 和 `rw`。两者标识不同。后者仅可写当前 profile，要求显式 `--unverified` 且不发通行证。 |
| M2-03 | 已确认，相同版本可复用过期预设 | 每次从配置的 DSH_HOME 重新导出，原子替换诊断副本。通行证绑定预设来源。覆盖同路径同版本替换与 YAML 内容变化。 |
| M2-04 | 已确认，销毁代理容器会丢失待补写的明细 | 在删除容器前通过鉴权接口停止接收新转发并提取明细。真实 Docker 中同时阻断日志和错误标记写入，宿主成功恢复 1/1 条。无法核实用量时阶段报错。 |
| M2-05 | 外部套件加固 | 拒绝套件自带的 `leak_allow.json`，例外仅由运行器维护，防止套件自行扩大全局放行范围。 |
| M2-06 | 已确认，第三方 zstandard 兼容路径可一次解出过量数据 | 校验帧边界，限制解码窗口与单次读取量。回归覆盖已知和未知内容长度、多帧、截断和超限。 |
| M3-01 | 合成外部判分器已复现旧分复用 | 评分指纹纳入可追踪的脚本目录、私有数据、参数文件和传入环境。逐次修改辅助模块、真值、允许的环境变量都会触发重评。无显式依赖版本时不复用旧分。 |
| M3-02 | 标准输出混入候选文本时存在条件性风险 | 必须通过 `{result_file}` 写入唯一成绩对象，拒绝重复键与无效文件。日志中的通过声明无法覆盖文件中的未通过。 |
| M3-03 | 已确认，原清单未排除额外文件 | 校验完整分包目录树，在导入包内业务模块前拒绝未知文件、目录、链接和硬链接。覆盖额外答案、模块及与标准库同名的文件。 |
| M3-04 | 已确认，缺少正向参考解仍可能成功退出 | 删除参考解的副本会触发 `MISSING_ORACLE` 并非零退出。完整题库的正向自检通过。 |
| M4-01 | 已确认，评分卡未沿用主报告的实验检查 | 同步检查计划、模型、验证状态、重复作答和评分冲突。检查失败时保留观测值和原因，隐藏相关区间、p 值与性价比。 |
| M4-02 | 已确认，预跑质量标记可被忽略 | 校准、样本量估计和难度加权共用质量检查。未验证、重抽、标记未知、同格多答或同戳评分冲突会中止使用，校准不会改写选题。 |
| M4-03 | 已确认，缺席候选臂缩小了检验族 | 计划、实际和排除记录中的候选臂共同决定检验总数。缺测项按 p 值为 1 参与校正。 |
| M5-01 | 已确认，无界上限在 HTML 中丢失 | JSON 数值仍遵守有限数约束，另存区间与整格的显示文本。Markdown 和 HTML 对无界上限均显示 `+∞`。 |
| M5-02 | 已确认，极小 p 值可能显示为零 | 主表共用服务端的 p 值格式，验证样例为 `1.82e-12`。 |
| M5-03 | 已确认，两端舍入结果可不同 | 正确率、分差和配对区间共用显示文本。33/80 显示为 41.2%，分差 +1.25 显示为 +1.2。 |
| M6-01 | 已确认，抓取未固定修订且未核验答案 | 固定上游提交并核验 5 份 Parquet 文件及 8 对题面与答案摘要。Windows 重建统一使用 LF，实际落盘的 16 份文件全部匹配。仓库仅保存来源与摘要。 |

## 两路独立复核与二次修订

针对首轮修订 `52f94df`，分两路派出独立的 **DSH（Cherry · DeepSeek V4.1 Flash 1214）** 只读复核（第一路覆盖 M1-01 至 M2-06，第二路覆盖 M3-01 至 M6-01）。两路均确认未发现阻断项，原 20 项主修复路径及 M1-03 正式 CLI 异议均成立，同时发现 1 项中危回归（M3-01）、1 项中危待验证缺口（M2-03）及若干低危残余。全部已对照源码逐项核实并完成二次修订：

| 复核项 | 关联编号 | 级别 | 核实结论与二次修复 |
|---|---|---|---|
| 外部判分指纹随进程环境漂移 | M3-01 | 中（回归） | 已确认。`_external_inputs` 原对整份 `_external_env()` 求摘要且哈希解释器文件，导致切换 `TEMP`/`PATH`/venv 或跨机判分时 `grading_id` 漂移并被 `compatible_items` 剔除配对。已改为仅绑定 `DSHB_EXTERNAL_ENV_ALLOW` 语义变量、`OFFICE_BENCH_PRIVATE`/`DSHB_PRIVATE_ROOT` 目录内容（按逻辑变量名而非宿主路径）及脚本/文件参数，跳过标准解释器二进制本身；链接拒绝报错补充路径与迁移提示。 |
| 通行证未绑定包内内置预设 | M2-03 | 中 | 已确认。真实 `profiles/web/package.json` 通过 bundle 引用内置预设，原 `preset_source` 仅哈希 `profiles/web`。已在 `preset_fidelity.live_preset_digest` 中绑定实测内置预设定义，由 `write_verified`/`check_verified` 校验（同版同路径替换包内预设即失效），并已在真实 DSH 0.2.2-rc.5 验证确定性；同时修复 `presets_dump` 遗漏 `docker` 参数。 |
| 内部入口缺 `_pending` 检查 | M1-03 | 低 | 已确认。`_run_slots_locked` 现无条件计算 `pending_grid` 并写入 `_pending`，直接调用 `run_slots` 且未传 `_require_verified`/`_max_new` 时零待答也不再建 `Gate` 或起代理。 |
| Python 3.14 内置 zstd 截断行为 | M2-06 | 低 | 已确认（既有行为）。重写 `compression.zstd` 分支为逐帧受限解压（限制压缩输入、`window_log_max=26`、分块读取），截断尾帧或尾随垃圾时保留此前完整帧，与第三方 `zstandard` 分支语义一致。 |
| JS 题预置 `node_modules` 提示 | M2-01 | 低 | 已确认。保留 `stage_workspace` 的 fail-closed 拦截，并在 `check_tasks.py` 与 `bench.py setup` 提前报错提示。 |
| 配置模板 `rw` 说明过期 | M2-02 | 低 | 已确认。同步 `config.example.json` 与 `configs/*.example.json` 共 6 份模板的 `_docker_home_mount说明`。 |
| 单臂评分卡隐藏基准 CI | M4-01 | 低（回归） | 已确认。仅存在基准臂时保留其各轴置信区间；当基准臂自身存在同戳评分冲突时仍正确抑制。 |
| 三臂评分卡误报评分标准不一致 | M4-01 | 低 | 已确认。改用逐臂完整配对集合调用 `design_issues` 与 `complete_repeats`，消除被第三臂波及导致的误报；全臂交集缩减时改为准确注明覆盖缩减并抑制截断子集配对推断，引导以主报告逐臂完整配对为准。 |
| `sample_size --calibration` 绕过质量门 | M4-02 | 低 | 已确认。`calibrate.py` 输出升至 `schema_version=2` 并附 `quality` 核验字段与 `pilot_digest`；`sample_size --calibration` 校验质量元信息与摘要，拒绝旧版或篡改校准文件。 |
| 其余展示列与轴图舍入差异 | M5-03 / M5-01 | 低 | 已确认。为总览全部数值列、分维度费用、配对功效与评分卡轴分补充服务端 `*_display` 字段并由 HTML 优先消费；修正 `_ratio_interval` 对 `-∞` 的符号处理。 |
| `check_tasks` 漏查 C-Eval 答案摘要 | M6-01 | 低 | 已确认。`check_tasks.py` 的本地抓回分支现同时核对明文 `hidden/answer.json` 与答案桶内 `answer.json` 的 `answer_json_sha256`。 |

## 二轮独立复核与三轮收口

针对提交 `0dd331b` 追加两路独立的 **DSH（Cherry · DeepSeek V4.1 Flash 1214）** 对抗复核，进一步发现 5 项中危边界问题与多项低危残余，均已逐项核实并完成收口：

| 复核项 | 关联编号 | 级别 | 核实结论与收口修复 |
|---|---|---|---|
| 内置 zstd 截断炸弹内存放大与大读缓冲 | M2-06 | 中 | 已确认。原 `get_frame_size` 失败后的回退解压路径以及 `source.read(limit+1)` 预分配均可在小截断文件上放大内存。已改为纯 Python RFC 8878 帧边界扫描 + 64 KiB 分块读取，截断帧零解压直接返回 `truncated_zstd`，40 MiB 截断炸弹峰值内存 < 512 KiB，与第三方分支语义完全统一。 |
| `presets_dump` / `factory_headless_rows` 未清洗环境 | M2-03 | 中 | 已确认。原直接继承 `os.environ` 并合并 `cfg.env`，会带入宿主密钥、代理且未禁用遥测。已改用 `isolation.clean_env` 并强制回写隔离 `DSH_HOME`；`check_verified` 先查本地绑定再调 DSH，`--unverified` 直接放行。 |
| 通行证未绑定出厂 headless 配置与优先级错位 | M2-03 | 中 | 已确认。`live_preset_digest` 现对齐 `preset_rows` 优先级（先内置 `preset-*` 后插件文件），并同步绑定 `factory_headless_rows`（插件预设臂同样受约束），已在真实 DSH `0.2.2-rc.5` 验证确定性；`find_preset_file` 补齐 `docker` 参数。 |
| 外部判分跨机漂移与包装脚本漏绑 | M3-01 | 中 | 已确认。`criteria["command"]` 改为规范化便携命令（解释器归一、私有根内路径转 `{private_root}/...`）；跳过解释器仅限标准运行时/包装链并支持 `pythonw`/`pypy`，不误跳过私有目录内同名自定义脚本；无扩展名/非白名单扩展名脚本同样绑定所在目录；禁止将 `{work_dir}`/`{deliverables}` 作为脚本执行；私有根按去重目录内容集合绑定（消除环境变量别名漂移）；POSIX 环境变量放行改为精确匹配大写私有根键。 |
| `leakcheck` `samefile` 异常 fail-open 与 Docker JS 预检 | M2-01 | 低 | 已确认。`leakcheck.scan_dir` 为 `os.path.samefile` 补 `OSError` 捕获确保断链 fail-closed；`cmd_setup` 与 `stage_workspace` 在 Docker 模式下同样拦截 JS 题预置 `workspace/node_modules`。 |
| 私有 `_execute_slots` 缺 `_pending` 默认放行 | M1-03 | 低 | 已确认。保留并发冲突先检，之后缺 `_pending` 时 fail-closed 直接返回，不建 `Gate` 或代理。 |
| 单臂评分卡质量检查与三臂缺题提示计数 | M4-01 | 低 | 已确认。单臂基准现同样执行 `outcomes.quality_issues` 与多平台检查，脏数据时抑制基准 CI；三臂截断场景的 `misaligned` 提示改报逐臂完整配对缺题数与全臂共同题缺题数。 |
| 校准文件边界校验与自证说明 | M4-02 | 低 | 已确认。`sample_size --calibration` 严校验 `type(schema_version) is int`、必填非空 `final`、并对原始 `pilot_passes` 与 `final` 整体核对 `pilot_digest`（该摘要用于防误用/旧文件自检，不替代加密签名）；`calibrate.py` 额外记录 `complete` 与 `unpiloted` 计数。 |
| 诊断表与分歧浏览器的剩余舍入差异 | M5-03 | 低 | 已确认。为 `diagnostics`、`tool_stats` 与 `disagreements` 补充服务端 `*_display` 字段并由 `html_report.py` 优先消费。 |
| `check_tasks` 受 `DSHB_ANSWERS` 影响与缺摘要静默跳过 | M6-01 | 低 | 已确认。`check_tasks.py` 强制核验本地 `tasks/_answers.bin`（忽略 `DSHB_ANSWERS` 并提示），并对 `upstream.json` 缺少 `answer_json_sha256` 报错。 |

## 迁移与验证范围

- 升级前备份账本和交付物。重新执行 `setup`，并在实际作答前用 `--plan` 复核题数。评分指纹发生变化，按 [README](../README.md) 统一重评已归档答卷。保留旧账本原样，既有 `archive_error` 仍需核实是否已经形成有效答卷。
- 外部判分器需按[接口说明](technical.md#external-grader)提供专用结果文件，并为无法自动追踪的动态依赖声明版本。旧版 `final_ids.json` 需重跑 `calibrate.py`（或改用 `sample_size.py --pre`）。回归使用合成判分器，没有运行第三方私有 Office 判分器。
- 测试机与评分机使用[同一提交的配套分包](split-release.md)。先对照可信的整包摘要，再在全新目录中校验。日常命令仅允许测试端额外保留配置和运行目录。清单本身无法认证发行者身份。
- 二轮复核收口后回归覆盖 Windows（Python 3.14.3，977 通过、7 项平台/权限跳过）与 WSL Ubuntu（Python 3.14.4，975 通过、9 项跳过）；并在真实 DSH `0.2.2-rc.5` + Docker 下完成精简测试包与评分包离线联调及两次独立打包逐字节比对。未调用付费模型。
- 进程清理以 Windows Job 或 POSIX 进程组为边界。模拟启动器验证了普通子进程的清理。主动脱离 POSIX 进程组的程序仍需系统级隔离，`env` 模式不提供安全沙箱。
