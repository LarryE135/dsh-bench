# DSH-Bench 精简评分包

请在独立评分机的空目录解压。该包包含 Mini 和 Focus 共用的 8 题及 v7 独立 4 题的判分材料。不要交给被测进程。除测试机导出的答卷 ZIP 外，无需其余运行文件或 API 密钥。

主机需要 Python 3.9+。默认使用 Docker。先联网安装依赖和构建镜像，也可以在其他主机构建并用 `docker save`、`docker load` 搬运。评分时无需模型服务。若已有装好 Python 和 openpyxl 的可信镜像，可使用 `--image 镜像名`，报告会记录其镜像 ID。

先对照可信来源的 `SHA256SUMS.txt` 核对下载包，再在全新解压的目录中运行 `verify`。请把虚拟环境、交卷 ZIP 和评分结果放在包目录外。校验会拒绝清单外的文件、目录和链接。

```sh
python -I -B bench/exchange.py verify
python -m pip install -r requirements.txt
docker build -t localhost/dsh-grader:1 docker
python bench/exchange.py score ../mini.zip --check
python bench/exchange.py score ../mini.zip --out ../scores.json
```

评分工具按交卷清单识别题单。评 v7 时将两条命令的 `../mini.zip` 换成 `../v7.zip`，并指定新的输出文件。工程题只运行指定源码。交卷时未交齐的题记为未通过，仍计入分母。传输中丢失源码或收到残缺工程时，验卷失败，需重新核对交卷包。

`--check` 只核验版本、提交、题单、公开题目指纹、遍次和交付物摘要，不执行代码。正式评分复用原判分器，默认在禁用网络的一次性容器中运行提交的程序。没有 Docker 时不会自动改在宿主机执行。仅对已经审阅、可信的本地答卷可以显式使用 `--host`，这会直接在宿主机执行提交代码。

每次指定新输出文件。JSON 包含总通过数、各维度通过数及逐题 `pass`、`frac`、`status`、`grading_id` 和耗时。超时、异常退出与未交文件均保留在分母中。评分故障会停止出分，保留原答卷，修复后直接重评即可。出现 `flagged=true` 时请检查 `quality_issues`。未完成环境验证、发生重抽或缺少相应记录都会触发标记。旧答卷中的未知值保留为 `null`。

摘要用于发现误传和内容变动，无法证明提交人身份或排除人为改卷。公开的评分材料也不能保证盲测。请记录测试机配置与答卷 ZIP 的 SHA-256 并通过可信渠道交接。
