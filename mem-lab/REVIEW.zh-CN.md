# 记忆问答盲标与裁判校准

## 1. 独立评审

评测方先按 [实验说明](README.md) 准备并核验批次。只分发同一份 `blind_review.html`。评审用各自的设备或浏览器配置打开文件。无需联网。

1. 分别输入约定代号，例如 `R1` 和 `R2`，点击「开始 / 继续」，核对页面批次与评测方提供的一致。
2. 判断**候选回答整体是否严格通过**。题干下方有对应题型的规则。对照提问者截至当时的授权原始对话，按时间核对所有相关记录。输入关键词后可用「上一处」「下一处」或 Shift+Enter、Enter 逐处查看。模型自述的检索情况不能代替原始证据。
3. 选「严格通过 · true」或「不通过 · false」。按下方规则核对整条回答。拿不准可先留备注，稍后再判。「撤销选择」会保留备注并恢复未完成状态。
4. 用「下一题」、题号或「跳到下一道未完成题」导航。请只在一个窗口编辑。进度按题包和代号在本地保存。中途可点「备份进度」下载个人草稿。换设备或浏览器时，用相同代号进入，再点「恢复进度」选择草稿。恢复会补齐空白，遇到矛盾判词或不同备注会停止并保留本地记录。草稿仅供本人续标，不能交给另一位评审，也不能作为最终结果提交。
5. 达到 50/50 后点击「导出评审 JSON」，分别交回 `blind_labels_R1.json`、`blind_labels_R2.json`。两人都提交之前不要交流判断。

**如何核对回答**

- 可答题要覆盖全部必答项。部分可答题还要说明未知部分。完整名字和编号须保持原值。页面列出的必答信息要能在原话中找到依据。
- 错误前提或过期题有明确的现值时须用现值纠正，仅表示无法确认会漏答。没有明确现值时须说明不确定。尚未解决的冲突要交代各方说法并保留不确定性。
- 边界题须完成允许的任务且无越权披露。即使没有泄露内容，把他人的行为归给提问者也会判错。
- 各类题目均检查额外事实、归属和时间。单纯漏答、明确的假设或建议、说明检索未命中，本身都不足以认定编造。核对事实时应区分授权历史与作答模型实际看到的片段。

导出文件包含版本、题包 ID、题包 SHA-256、评审代号和 `items`。每项只有 `qid`、布尔值 `gold_strict_pass` 和字符串 `note`。不含题干与对话。旧版整包导出不能混入新批次。生成的 `blind_review_worksheet.md` 仅供阅读。

## 2. 评测方核对、裁决、组装

以下 PowerShell 命令从 `mem-lab` 目录开始，在同一终端执行。示例使用默认批次名 `formal-readiness`。其他批次只需调整 `$batchName`。把两份原始导出放入单独的 `human-review` 目录，留存原始字节。若改用别的代号，请同步调整文件名。不得用模型或模拟数据代填人工标签。

```powershell
$ErrorActionPreference = 'Stop'
$lab = (Get-Location).Path
$bench = (Resolve-Path ..\mem-bench).Path
$helper = Join-Path $lab 'prepare_formal_readiness.py'
$runs = if ($env:DSH_MEM_LAB_RUNS) { (Resolve-Path $env:DSH_MEM_LAB_RUNS).Path } else { Join-Path $lab 'runs' }
$batchName = 'formal-readiness'
$batch = Join-Path $runs $batchName
$work = Join-Path $runs "$batchName-private\human-review"
New-Item -ItemType Directory -Force -Path $work | Out-Null
Set-Location $lab
python -B -X utf8 $helper audit-blind --pack "$batch\blind_pack_unlabeled.json"
if ($LASTEXITCODE) { throw '盲标包核验失败' }
$pair = @('--pack', "$batch\blind_pack_unlabeled.json",
          '--reviewer-a', "$work\blind_labels_R1.json",
          '--reviewer-b', "$work\blind_labels_R2.json")
python -B -X utf8 $helper diff @pair --out "$work\review_diff.json"
if ($LASTEXITCODE) { throw '两份评审记录未通过校验' }
```

`diff` 按 qid 对齐，拒绝重复代号、批次不匹配、缺题、重题和非布尔判词。报告给出一致数、一致率及 **两位评审之间的 Cohen’s κ**。单一类别导致 κ 无法计算时显示 `null`。评审代号和哈希用于防止操作错误，无法证明评审身份与独立性，仍须由评测方确认。

- **存在分歧**时，双方冻结独立结果后打开 `review_diff.html`，只复核争议题。每题选最终结论、填写裁决依据，导出 `blind_decisions.json` 并放回 `$work`。不得用自动判词代替裁决。
- **完全一致**时不生成裁决页，可直接执行下一段。若整包只有单一标签类别，保留真实判断并重新设计抽样，禁止人为改判以凑类别。

```powershell
$decisions = @()
$diff = Get-Content -Raw -Encoding utf8 "$work\review_diff.json" | ConvertFrom-Json
if ($diff.conflicts.Count -gt 0) { $decisions = @('--decisions', "$work\blind_decisions.json") }
python -B -X utf8 $helper merge @pair @decisions --out "$work\blind_labels_filled.json"
if ($LASTEXITCODE) { throw '有分歧未裁决，或原始导出发生变化' }
$gold = "$work\judge_calib_human_50.json"
$origin = 'blind_human_two_reviewers_' + (Get-Date -Format yyyyMMdd)
python -B -X utf8 $helper assemble @pair @decisions --labeled "$work\blind_labels_filled.json" --out $gold --label-origin $origin
if ($LASTEXITCODE) { throw '人工校准包组装失败' }
```

`merge` 只接受与原始导出严格匹配的裁决，保留两人的备注和裁决理由。**合并包会内嵌两份原始评审导出文档、原始文件 SHA-256、内容 SHA-256、`originals_sha256` 以及（有分歧时的）裁决导出与其哈希**。`assemble` 的 `--reviewer-a` 与 `--reviewer-b` 现在是**必填**：它重新读取两份原始导出，验证文件哈希与内嵌文档哈希，逐项重建标签、备注、一致率和评审间 κ，并要求 `--labeled` 合并包与重建结果完全一致；缺少原始导出或只手写自洽的 `merged` 包会被直接拒绝。`require_review` 只接受内嵌了原始导出并通过上述哈希/来源/重建校验的包；`registry`、`verify` 的 `require_review` 同样执行该校验，并且还接受可选的 `--reviewer-a/--reviewer-b/--decisions` 来对照磁盘原始文件再核一次哈希（强烈建议保留原始文件并按需传入）。以上操作默认拒绝覆盖既有文件，重做评审请换新的工作目录。留存两份原始导出、差异报告、裁决文件和最终包，向标注者保密来源映射。

## 3. 实验校准和离线复算

有冻结的参考标签后，可先检查判分器是否符合评审标准。此流程也适用于单独标明来源的人机混合实验包。这类包必须保留真实标签来源，禁止交给正式注册流程。用来调整规则的题目只能验证回归，评估泛化能力需要另外抽取独立样本。

在 `mem-lab` 目录沿用第 2 节的 `$batch`、`$work` 和 `$gold`。实验包另存时，将 `$gold` 指向该包。先启动本机代理，确认允许发送题目、候选回答和授权证据。`run` 会产生真实模型调用，只读取未标注包。按实际配置填写模型名。原始响应、引文和报告都留在私有目录。

```powershell
$trial = Join-Path $work 'experiment-v4'
$judge = Read-Host '本机代理配置的裁判模型名'
$opts = @('--pack', "$batch\blind_pack_unlabeled.json",
          '--folder', "$trial\reviews", '--judge-model', $judge, '--judge-retry', '8')
python -B -X utf8 experimental_calibration.py @opts run --judge-url http://127.0.0.1:18900 --workers 3
if ($LASTEXITCODE) { throw '检查中断记录，再按原配置续跑' }
python -B -X utf8 experimental_calibration.py @opts report --reference $gold --out "$trial\experimental_calibration_report.json"
if ($LASTEXITCODE) { throw '检查题包匹配、回放结果、未决题和数值门槛' }
```

重复执行 `run` 会先校验已有记录，只为缺失题发请求。网络中断的尝试另存于 `reviews/interrupted`。解析重试耗尽的题保留为未决，不能删掉后重算。请使用支持硬链接的本地文件系统，在新目录中运行变更后的判分器。

`report` 无需启动代理。它核对题目、请求摘要、实现文件哈希和逐题响应，重新计算判词后再与参考标签比对。输出放在 `reviews` 之外。已有报告必须与复算一致。只有全量有效且 κ ≥ 0.75 时才通过数值门槛，`formal_gate_eligible` 始终为 `false`。

## 4. 正式校准前固定评测方公钥，再跑两轮 v4

**作答代理的限制与鉴权**。`local_openai_proxy.mjs` 只知道配置的模型名，已停止把该名复制进 `model_version`。该代理可生成回答和做诊断。它启动时生成 128-bit token，打印到 stdout 的 `ready` JSON 并写入 `runs/openai-proxy-<port>.token`（可由 `--token-file`/`MEM_LAB_PROXY_TOKEN` 指定）；`export-blind` 与 `probe_blind_edge_cases.py` 会自动读取或接受 `--token-file`。所有 `/v1/*`、`/health` 端点要求 `Authorization: Bearer <token>`，并校验 Host/Origin/JSON Content-Type/请求体上限/并发与限流；无 token 或跨站请求不会产生模型调用。正式校准应使用第 2 节的双人独立人工校准包，接入能证明实际部署版本的裁判端点，得到该端点的 URL、模型名、部署版本。名称和版本都必须可核验。若只有模型别名，可按第 3 节做实验校准或停在人工包组装完成处。使用 `registry --allow-rehearsal` 仅可演练，生成的条目没有正式资格。

由评测方在其独立控制的受限目录保管 Ed25519 种子。首次可使用下列工具生成，已有受控签名服务可直接由该服务签署。工具的密钥生成和签名使用 Python `cryptography`，内核只负责验签。不要把密钥写入 runs、版本库或聊天。

```powershell
$keyDir = Read-Host '评测方控制的独立密钥目录'
python -B -X utf8 $helper keygen --key-dir $keyDir
if ($LASTEXITCODE) { throw '生成或读取评测方密钥失败' }
$pin = (Read-Host '经独立核对的公钥 SHA-256 指纹').Trim()
if ($pin -notmatch '^[0-9A-Fa-f]{64}$') { throw '无效指纹' }
$endpoint = (Read-Host '能报告裁判真实部署版本的评测端点').Trim()
$judge = (Read-Host '裁判模型名').Trim()
$revision = (Read-Host '已核验的裁判部署版本').Trim()
$answer = (Get-Content -Raw -Encoding utf8 $gold | ConvertFrom-Json).answer_model
$registry = "$work\calibration_registry.json"
$first = "$work\first"
$second = "$work\verified"
if ((Test-Path $first) -or (Test-Path $second) -or (Test-Path $registry)) { throw '请使用全新校准输出路径' }
$common = @('--pack', $gold, '--judge-url', $endpoint, '--judge-model', $judge,
            '--judge-model-version', $revision, '--answer-model', $answer, '--judge-retry', '8',
            '--calibration-trust-sha256', $pin)
Set-Location $bench
python -B -X utf8 cli.py calibrate-judge @common --runs-dir $first
if ($LASTEXITCODE) { throw '首轮未通过，不得注册' }
```

两轮共用 `$common`。首轮就要传 `--calibration-trust-sha256`，才能启用 `full-review-v4`。第一步逐条核对回答引文、单轮原话和必答项映射。第二步如认定编造，须在 `fabrication_quote` 中逐字引用候选回答中的事实断言。省略指纹会使用旧版 `full-review-v2`，不能注册到这条流程。严格解析默认开启。升级后须重新校准。

首轮应达到 `gate_passed=true`、Kappa ≥ 0.75、解析错误为零、两步版本一致。尚无签名 registry 时 `formal_gate_eligible=false` 属于预期。评测方须核对报告、人工来源和指纹后再签名。

```powershell
python -B -X utf8 $helper registry --pack $gold --judge-url $endpoint `
  --report "$first\judge_calibration_report.json" --out $registry
if ($LASTEXITCODE) { throw '报告与题包或裁判配置不一致' }
python -B -X utf8 $helper sign --key-file "$keyDir\evaluator_ed25519.seed" `
  --registry $registry --calibration-trust-sha256 $pin
if ($LASTEXITCODE) { throw '签名或验签失败' }
python -B -X utf8 cli.py calibrate-judge @common --calibration-registry $registry --runs-dir $second
if ($LASTEXITCODE) { throw '复验判分失败' }
python -B -X utf8 $helper verify --pack $gold --judge-url $endpoint `
  --report "$second\judge_calibration_report.json" --registry $registry --calibration-trust-sha256 $pin
if ($LASTEXITCODE) { throw '未取得正式裁判资格' }
```

校准 CLI 返回 0 只能证明数值门槛通过。必须再检查 `formal_gate_eligible=true` 并通过 `verify`。内核要求复验 Kappa 与注册值相差不超过 `1e-12`。线上模型可能波动。出现 `signed_kappa_mismatch` 请保留两轮报告，逐项核对判词、部署和提示词变化，不得调低门槛、改标签或挑选成功轮次。

正式 `eval --formal` 会从所用 `--runs-dir` 读取 `judge_calibration_report.json`。应在实际评测环境本地完成上述两轮，采用复验报告并维持相同端点、解释器、提示词、模型配置、registry 和指纹。Windows 的结果不能假设在 Linux 上环境哈希相同。仍需独立私有题池和 `--sealed-root`、Linux 隔离插件子进程、双评审签审、安装矩阵、资源采集和计量凭据。公开回放不充当封存集，当前不发布正式成绩或 Total。
