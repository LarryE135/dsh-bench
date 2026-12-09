# 第三方许可证全文

本目录随仓库与发布包一起分发，满足各上游许可「随分发物附许可证 / 保留版权与许可声明」的要求。
逐题对应关系以 `manifest/manifest.csv` 的 `license` 列为准；出处与再分发条件见根目录 `NOTICE` 与 `THIRD-PARTY-DATA.md`。

| 文件 | 适用的题 | 上游 | 说明 |
|---|---|---|---|
| `Apache-2.0.txt` | `long-lb2-*`（17 题） | LongBench v2（zai-org/LongBench-v2 数据集卡 `license: apache-2.0`） | Apache License 2.0 原文。上游数据集未提供 NOTICE 文件 |
| `MIT-Exercism.txt` | `code-poly-python-*`、`code-poly-javascript-*`（20 题） | Aider Polyglot（Aider-AI/polyglot-benchmark），题目源自 Exercism python / javascript track | 原文取自 exercism/python 与 exercism/javascript 仓库的 LICENSE（两者逐字相同） |
| `MIT-MMLU-Pro.txt` | `know-mmlupro-*`（16 题） | MMLU-Pro（TIGER-Lab/MMLU-Pro 数据集卡 `license: mit`） | MIT 原文；数据集卡只声明许可、没有给出版权行，这里按数据集作者署名。注意 GitHub 上的 MMLU-Pro 代码仓库是 Apache-2.0，与数据集许可不同 |
| `CC-BY-SA-4.0.txt` | `office-ssb-*`（20 题） | SpreadsheetBench Verified | CC BY-SA 4.0 法律文本原文。衍生题单需以相同许可共享 |

不在本目录的：

- **LiveCodeBench**（`code-lcb-*`，33 题）：题面版权归 LeetCode / AtCoder，**仅限评测研究**，没有可随附的开放许可证文本；见 `THIRD-PARTY-DATA.md`。
- **C-Eval**（CC BY-NC-SA 4.0）：不随包发布，只披露题号，本地抓回后由使用者自行遵守。
- **自建题**（64 题）：CC0，见根目录 `LICENSE` 的范围说明。
