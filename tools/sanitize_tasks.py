#!/usr/bin/env python3
"""清理题目目录里会暴露“题源/测试/出题人”的东西（维护用；幂等，可重复运行）。2026-11-04 v1.3 加入；
审计 C-F03 扩展：同时处理 hidden/（含 golden.xlsx）并把 xlsx 元数据/外链路径清理由 strip_xlsx_meta 统一完成。

1. Aider Polyglot（来自 Exercism）：
   - 删掉以点开头的目录（如 .approaches 是官方“解题思路”，等于把答案思路交给模型）和 .eslintrc、LICENSE（许可记在题单里）；
   - package.json 换成中性的最小配置；babel.config.js 改用通用的 @babel/preset-env（原来是 @exercism/... 预设）。
2. SpreadsheetBench / 所有 xlsx：workspace 与 hidden 下的 xlsx/xlsm 都调用 strip_xlsx_meta.strip_one：
   - docProps 的 creator/lastModifiedBy/Company/Manager 等脱敏；
   - xl/workbook.xml 的 x15ac:absPath 绝对路径删除；
   - xl/externalLinks 关系里的本机/云端路径换成中性相对名。
用法：python tools/sanitize_tasks.py <tasks_dir>   （tasks 目录需已 unpack，hidden/ 才会被处理）
"""
import io, json, os, re, shutil, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from strip_xlsx_meta import strip_one  # noqa: E402

PKG = {"name": "app", "version": "1.0.0", "private": True, "scripts": {"test": "jest"},
       "devDependencies": {"@babel/core": "^7.25.2", "@babel/preset-env": "^7.25.4", "babel-jest": "^29.7.0",
                           "core-js": "~3.37.1", "jest": "^29.7.0"}}
BABEL = "module.exports = {\n  presets: [['@babel/preset-env', { targets: { node: 'current' } }]],\n};\n"
ABSPATH = re.compile(rb"<mc:AlternateContent[^>]*>(?:(?!</mc:AlternateContent>).)*?x15ac:absPath(?:(?!</mc:AlternateContent>).)*</mc:AlternateContent>", re.S)


def clean_polyglot(ws):
    for n in os.listdir(ws):
        p = os.path.join(ws, n)
        if n.startswith(".") and os.path.isdir(p):
            shutil.rmtree(p)
        elif n in (".eslintrc", "LICENSE"):
            os.remove(p)
    if os.path.exists(os.path.join(ws, "package.json")):
        # newline="\n"：Windows 上文本模式默认写 CRLF，会让已清洗过的文件每次重跑都产生纯换行符 diff
        with open(os.path.join(ws, "package.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(PKG, f, indent=2)
        with open(os.path.join(ws, "babel.config.js"), "w", encoding="utf-8", newline="\n") as f:
            f.write(BABEL)


def clean_xlsx(path):
    """兼容旧调用名：现在委托给 strip_xlsx_meta.strip_one（含 externalLinks/absPath/docProps）。"""
    return strip_one(path)


def main(tasks):
    n = 0
    for tid in sorted(os.listdir(tasks)):
        tdir = os.path.join(tasks, tid)
        if not os.path.isdir(tdir) or tid.startswith("_"):
            continue
        ws = os.path.join(tdir, "workspace")
        if os.path.isdir(ws):
            if tid.startswith("code-poly-"):
                clean_polyglot(ws); n += 1
        # 审计 C-F03：hidden/ 里的 golden.xlsx 等同样清洗（workspace 与 hidden 都走同一套）
        for sub in ("workspace", "hidden"):
            base = os.path.join(tdir, sub)
            if not os.path.isdir(base):
                continue
            for root, _, files in os.walk(base):
                for f in files:
                    if f.lower().endswith((".xlsx", ".xlsm")):
                        n += int(clean_xlsx(os.path.join(root, f)))
    print("cleaned", n)


if __name__ == "__main__":
    main(sys.argv[1])
