# 公开样例与验收记录

[返回导航](../README.md) · [实验说明](../LAB.md) · [分模块检查](../MODULES.md)

这些文件来自合成数据和内置对照，不是商业插件排名。GitHub 展示 HTML 源码；要查看报告，请下载后用浏览器打开对应 HTML 文件。

| 主题 | 文件 | 用途 |
|---|---|---|
| 配对检索 | [单轮 HTML](lab.html) · [原始 JSON](lab.json) | 对照保留、遗忘、主体隔离与预算 |
| 重复与回归 | [三轮 HTML](lab_repeat.html) · [三轮 JSON](lab_repeat.json) · [差异 HTML](lab_diff.html) | 查看间歇故障、证据漂移及修复前后变化 |
| 五维与专项 | [五维报告](smoke_leaderboard.html) · [专项诊断](diagnostic_scorecard.md) | 两种结果分别判读，专项不叠加进五维分数 |
| 模块验收 | [Windows](modules_windows.json) · [WSL](modules_linux.json) · [严格合并](modules_merged.json) | v0.2.8 阶段 506 项测试的历史归档快照（当前 `tests/modules.txt` 为 574 项）；同源码按测试 ID 核对，不能相加当作不同用例 |
| 变异验证 | [14 项定向变异](mutations.json) | 每项列出具体触发的断言，未执行全部变异 |

从 `mem-bench/` 执行以下命令，只复核随包证据，不运行候选插件：

```console
python -X utf8 -B cli.py lab-verify docs/samples/lab.json
python -X utf8 -B cli.py lab-verify docs/samples/lab_repeat.json
```

普通复核通过表示记录可重算。以上两个样例均包含故障目标，加 `--strict` 应返回 1。五维样例不附带旧批次的计量账本、逐题记录或评测密钥，不能用于 `verify-run`。生成自己的评测时请按[快速开始](../../README.md)为每批指定独立输出目录，完整运行记录和密钥分开保存。
