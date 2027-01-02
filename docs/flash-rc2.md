# Windows x64 上的原生 PTC 与 Flash 双臂对照

使用完整仓库或完整包，在独立 headless profile 中运行。对照臂为出厂 PTC + pwsh，候选臂为 Flash Lean v3.5 + fl_bash。比较对象是整套预设，单独归因 Shell 性能需要另设对照。模板按实测组合锁定 DSH 0.4.0-rc.2、dsh-flash-presets 0.4.6-alpha1、OpenCode Go 的 deepseek-v4.1-flash，固定 reasoningEffort 为 `off`。这是 DSH 的请求档位，服务端仍可能返回 reasoning token。

另一个[三臂模板](../configs/plugin-ab.example.json)使用 alpha2。在 Windows x64 上，DSH 0.4.0-rc.2 和 0.4.1-alpha.2 的 headless 请求都在该模板的 Lean 臂同时声明 `pwsh` 和 `fl_bash`。该模板保留双 Shell，结果应与这里的独占 Shell 实验分开报告。

## 准备

先按根目录 README 安装 Python 依赖，在仓库根目录打开 PowerShell。使用 Node 24 和 npm，实测 Node 为 24.24.0。RC2 在 `setup` 时调用 pnpm 安装插件，下面的命令将 pnpm 放入临时目录，只调整当前终端的 PATH。在当前终端通过安全的环境变量设置 `OPENCODEGO_API_KEY`。请使用新的工作副本，避免和其他实验共用 runs 账本。CLI、预设、DSH_HOME 和配置副本都存放在临时目录中。

```powershell
$lab = Join-Path $env:TEMP ([guid]::NewGuid().ToString("N").Substring(0,8))
$env:DSH_HOME = Join-Path $lab "h"
npm install --prefix "$lab/pm" --no-audit --no-fund pnpm@11.21.0
$env:PATH = "$lab\pm\node_modules\.bin;$env:PATH"
pnpm.cmd --version
npm install --prefix "$lab/cli" --no-audit --no-fund '@deepseek-ai/dsh@0.4.0-rc.2'
npm install --prefix "$lab/src" --no-audit --no-fund dsh-flash-presets@0.4.6-alpha1
$cfg = Get-Content -Raw -Encoding UTF8 configs/flash-rc2.example.json | ConvertFrom-Json
$cfg.dsh_command = @((Get-Command node.exe).Source, "$lab/cli/node_modules/@deepseek-ai/dsh/lib/bin.js")
$cfg.dsh_home = $env:DSH_HOME
$cfg.work_root = "$lab/w"
$cfg.state_root = "$lab/s"
[IO.File]::WriteAllText("$lab/config.json", ($cfg | ConvertTo-Json -Depth 20), [Text.UTF8Encoding]::new($false))
python tools/preset_to_overlay.py --preset-file "$lab/src/node_modules/dsh-flash-presets/presets/flash-lean-ptc-v3-5.patch.yml" --preset flash-lean-ptc-v3-5 --dsh-version 0.4.0-rc.2 --ptc-shell fl_bash --out overlays/lean-v3-5-rc2.patch.yml --print-expect
python bench/bench.py --config "$lab/config.json" doctor
python bench/bench.py --config "$lab/config.json" setup
python bench/bench.py --config "$lab/config.json" smoke --plan
```

核对 `setup` 的预设保真、13 条活动规则和启动探针。RC2 的 headless 使用 tool-registry，缺少 Web 的 composedPreset，生成器在指定 `--ptc-shell fl_bash` 后核对 alpha1 组合包声明并显式停用 pwsh。启动探针在本机模型请求中检查唯一的外层工具 run_code 及 SDK 中的独占 Shell。该探针检查模型可见声明，实际调用可在会话的 `tool/ptc-dispatch` 事件核实。探针与作答代理都支持显式的 `x-opencode-session: {attempt}`，探针每次独立，作答按代理分配的本地路由生成稳定标识。

升级后请重新生成覆盖层并执行 `setup`。DSH 0.4 会整块替换 `system-prompt.config`，预设中的 `personaPrefix` 和 `personaSuffix` 要一起保留。预设未声明后缀时，不能自行附加指令。

请只用配置顶层的 `dsh_home` 指定实验目录。在配置的 `env` 中设置 `DSH_HOME` 会导致校验失败，大小写不同也一样。运行器会清除终端继承的 `DSH_FL_BASH`、`DSH_FLASH_SH` 等 DSH 开关。需要固定的开关写入配置的 `env`，修改后须重新验证。两版宿主的 `llm-pi-ai` 都要求 `reasoning_efforts` 至少包含一个模型支持的非 `off` 档位，实际使用的 `reasoning_effort` 仍可选 `off`。

## 选择计划，再作答

先定题单、遍次和非劣界。默认每臂每题 3 遍，3 槽 × 2 分片，共最多 12 路并发。所有答卷封存后再判分。下面的 smoke 和正式作答会调用上游。每条命令成功后再执行下一条。

```powershell
python bench/bench.py --config "$lab/config.json" smoke --max-new 4
python bench/bench.py --config "$lab/config.json" stage1 --suite full-trusted --plan
python bench/bench.py --config "$lab/config.json" stage1 --suite full-trusted --max-new 648
python bench/bench.py --config "$lab/config.json" report --suite full-trusted
```

- `full-trusted` 在首次作答前固定 108 题、91 簇，剔除当前判分器标记为低信任的 grep、paasio、promises、dot-dsl、pov。
- 两臂须采用相同并发设置。每个阶段的上游非 2xx 或中途断开比例必须低于 2%，重试前的失败也计入。先核对报告的设计和样本门槛，再看配对正确率差（Flash 减原生 PTC）。按模板预设的 5 个百分点非劣界，题级和簇级置信区间下限都要高于 −5 个百分点。完成 648 份作答本身不足以判定非劣效。
- 复核旧实验时保留原账本和原配置，执行 `python bench/bench.py --config <原配置路径> report --suite full`。`full` 保留原 113 题的顺序，限历史复核。两臂三遍的 678 份中有 30 份仅供诊断，不能据此判定非劣效。换用 `full-trusted` 过滤旧记录仍会触发计划不一致。新计划必须使用独立副本，从首次作答起记录 108 题的计划。
- 记录 `n_items`、`wall_n_items` 和 `cost_n_items`。单次断流可能造成计量缺失，分析器会从费用和 Token 比较中排除该题双臂全部遍次。价表仅用于统一估值，订阅实际扣量需另行核对。总用时为各答卷时长之和，受并发和供模延迟影响。
