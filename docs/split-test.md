# DSH-Bench 精简测试包

只在测试机解压本包。请将评分包、完整包和历史答卷放在被测进程无法读取的位置。本包没有答案、参考解或判分器。测试机需要 Python 3.9+、Node.js 20+、npm、DSH CLI 与相应的模型凭据。建议在测试目录外创建 Python 虚拟环境。Windows 可使用 `python -X utf8`。

先对照可信来源的 `SHA256SUMS.txt` 核对下载包，再在全新解压的目录中运行 `verify`。请把虚拟环境、交卷 ZIP 和评分结果放在包目录外。校验会拒绝清单外的文件、目录和链接。

```sh
python -I -B bench/exchange.py verify
python -m pip install -r requirements.txt
python bench/bench.py suites
python bench/bench.py doctor
```

首次运行 `doctor` 会生成 `config.json`。此后作答和导出会自动复核发行文件，允许测试包根目录多出 `config.json`、`runs/` 和 `runs_pre/`。请保留已有账本，重新执行严格的 `verify` 时使用新的解压目录。默认用 DeepSeek 官方接口和 `DEEPSEEK_API_KEY`。请根据实际服务调整模型、供应商和推理档位，密钥通过环境变量提供。默认 `std` 单臂、单遍、单槽。保留 `grading=manual`。若默认端口被占用，修改 `arms.std.proxy_port` 后重跑体检。

本版在 DSH 0.2.2-rc.5 上验证了 Standard 预设。`setup` 会检查同版出厂配置和本机请求路由，预览不发送付费请求。使用独立测试账号或虚拟机。默认 `env` 模式下被测程序能访问当前账号的文件，`setup` 还会把已有的 DSH 凭据复制到专用目录。不要分享这些目录。

```sh
python bench/bench.py setup
python bench/bench.py pre --suite agent-mini --plan
```

Mini 一遍 4 题通常要启动 5 次 DSH，每次可能包含多次模型请求。确认待作答数后运行下列命令。去掉 `--plan` 会实际调用模型并可能收费。`--max-new` 只限制新增答卷数。中断后使用相同命令续跑。

```sh
python bench/bench.py pre --suite agent-mini --max-new 4
python bench/exchange.py export --suite agent-mini --out ../mini.zip
```

要扩展到 8 题，保留原配置和 `runs_pre`，先用 `--plan` 确认只剩 4 份。同一实验下会复用已完成的题。

```sh
python bench/bench.py pre --suite agent-focus --plan
python bench/bench.py pre --suite agent-focus --max-new 4
python bench/exchange.py export --suite agent-focus --out ../focus.zip
```

独立挑战 `agent-v7` 可直接选跑，和前两套均无重题。一遍 4 份答卷，关账与授权两题各有一次修订，通常共启动 6 次 DSH。缓存题收取 `gateway/__init__.py`、`gateway/service.py` 和 `gateway/views.py`，对账题只收取 `reconcile.py`。其他辅助文件不会传到评分机。

如果指定源码缺失、文件和目录类型弄反，或单个源码文件超过 16 MiB，导出时会将整道工程题记为未交，保留其余答卷。无需为此重跑模型。若提示归档异常、链接或泄漏嫌疑，导出会停止，请先检查原始归档。

```sh
python bench/bench.py pre --suite agent-v7 --plan
python bench/bench.py pre --suite agent-v7 --max-new 4
python bench/exchange.py export --suite agent-v7 --out ../v7.zip
```

换模型、修改插件或变更题目会改变复用条件。配置多遍时请按实际待作答数调整限额。如果本地已有多次实验，导出时用 `--experiment` 指定计划中显示的实验标识。自定义配置时，作答命令把 `--config 路径` 放在 `pre` 前，导出命令放在 `export` 后。

只把导出的 ZIP 交给评分方。里面包含模型名、实验标识、题目与交付文件、状态、用时等必要字段。不会复制会话、请求日志、配置和工作区。交付文件本身由模型生成，外发前请检查内容。保留本地账本供复核用量。
