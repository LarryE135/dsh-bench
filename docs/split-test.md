# DSH-Bench 精简测试包

只在测试机解压本包。请将评分包、完整包和历史答卷放在被测进程无法读取的位置。本包没有答案、参考解或判分器。测试机需要 Python 3.9+、Node.js 20+、npm、DSH CLI 与相应的模型凭据。建议在测试目录外创建 Python 虚拟环境。Windows 可使用 `python -X utf8`。

```sh
python -m pip install -r requirements.txt
python bench/exchange.py verify
python bench/bench.py suites
python bench/bench.py doctor
```

首次运行会生成 `config.json`。默认用 DeepSeek 官方接口和 `DEEPSEEK_API_KEY`。请根据实际服务调整模型、供应商和推理档位，密钥通过环境变量提供。默认 `std` 单臂、单遍、单槽。保留 `grading=manual`。首次配置会安装依赖，预检不会向上游发送作答请求。

```sh
python bench/bench.py setup
python bench/bench.py pre --suite agent-mini --plan
```

一遍 4 题通常要启动 5 次 DSH，每次可能包含多次模型请求。确认待作答数后运行下列命令。去掉 `--plan` 会实际调用模型并可能收费。`--max-new` 只限制新增答卷数。中断后使用相同命令续跑。

```sh
python bench/bench.py pre --suite agent-mini --max-new 4
python bench/exchange.py export --suite agent-mini --out mini.zip
```

要扩展到 8 题，保留原配置和 `runs_pre`，将两条命令中的题单改为 `agent-focus`，输出改为 `focus.zip`。先用 `--plan` 确认只剩 4 份，同一实验下会复用已完成的题。换模型、修改插件或变更题目会改变复用条件。配置多遍时请按实际待作答数调整限额。自定义配置需给导出命令传相同的 `--config`。

只把导出的 ZIP 交给评分方。里面包含模型名、实验标识、题目与交付文件、状态、用时等必要字段。不会复制会话、请求日志、配置和工作区。交付文件本身由模型生成，外发前请检查内容。保留本地账本供复核用量。
