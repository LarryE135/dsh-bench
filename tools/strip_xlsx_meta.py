#!/usr/bin/env python3
"""去掉 xlsx 里的个人信息与出题人本机痕迹（审计 C-F03 扩展；幂等，可重复运行）。

为什么：SpreadsheetBench 的原始表格是真人做的，xlsx 里带着作者姓名、公司、本机绝对路径与临时目录。
题目本身不含这些信息，但文件元数据会跟着仓库/发布包一起公开 —— 属于不必要的个人信息暴露。
答案桶 tasks/_answers.bin 里的 hidden/golden.xlsx 同样是明文 zip（XOR 只是混淆），必须同等清洗。

处理范围（只改这些 XML 成员，其余 zip 成员逐字节保留，所以不影响表格内容、公式与样式）：
  - docProps/core.xml / docProps/app.xml：creator / lastModifiedBy / Company / Manager 等 → Anonymous；
    title / subject / description / keywords / category / contentStatus / HyperlinkBase 等自由文本字段 → 清空；
  - xl/workbook.xml：删掉 mc:AlternateContent 里的 x15ac:absPath（出题人本机/云端绝对路径）；
  - xl/externalLinks/_rels/*.rels：把指向本机/云端路径的外链 Target 换成中性相对名（保留 TargetMode 与结构）；
  - xl/comments*.xml / xl/persons/*.xml：作者名 → Anonymous。

用法：python tools/strip_xlsx_meta.py [tasks 目录]   # 默认 tasks；递归处理 workspace/ 与 hidden/ 下所有 xlsx/xlsm
"""
import glob
import os
import re
import sys
import zipfile

# 占位值不能是测试自己的名字：leakcheck 的关键词表里就有它（实测「DSH-Bench」会被判 19 条泄漏）
PLACEHOLDER = "Anonymous"
FIELDS = ("dc:creator", "cp:lastModifiedBy", "Company", "Manager")
TEXT_FIELDS = ("dc:title", "dc:subject", "dc:description", "cp:keywords", "cp:category", "cp:contentStatus", "HyperlinkBase")
ABSPATH = re.compile(rb"<mc:AlternateContent[^>]*>(?:(?!</mc:AlternateContent>).)*?x15ac:absPath(?:(?!</mc:AlternateContent>).)*</mc:AlternateContent>", re.S)
REL_TAG = re.compile(r"<Relationship\b[^>]*>")
REL_TARGET = re.compile(r'(\bTarget=")([^"]*)(")')
NEUTRAL_TARGET = "external_link.xls"
INLINE_PATH = re.compile(r'([A-Za-z]:\\|/Users/|/home/|https?://|\\\\[A-Za-z0-9_.-]+\\|d\.docs\.live\.net|Desktop|Documents|AppData|Temporary Directory|test_data_leakage)')


def _clean_docprops(name, txt):
    pat = r"(<(?:%s)>)([^<]*)(</)" % "|".join(f.replace(":", r"\:") for f in FIELDS)
    txt = re.sub(pat, r"\1" + PLACEHOLDER + r"\3", txt)
    pat2 = r"(<(?:%s)>)([^<]*)(</)" % "|".join(f.replace(":", r"\:") for f in TEXT_FIELDS)
    txt = re.sub(pat2, r"\1\3", txt)
    return txt


def _looks_like_path(target):
    t = target.strip()
    return ("/" in t) or ("\\" in t) or ("://" in t) or (":" in t) or t.lower().startswith("http")


def clean_member(name, data):
    """就地清洗单个 zip 成员；返回 (new_data, changed)。"""
    if name in ("docProps/core.xml", "docProps/app.xml"):
        txt = data.decode("utf-8", "replace")
        new = _clean_docprops(name, txt)
        return (new.encode("utf-8"), True) if new != txt else (data, False)
    if name == "xl/workbook.xml" and (b"absPath" in data or b"definedNames" in data):
        new = ABSPATH.sub(b"", data) if b"absPath" in data else data
        if b"definedNames" in new:
            # 模板残留的隐藏定义名可能指向出题人本机路径（如 37462 的 "A:\\Forecast Nov 98.mdb"）：换成中性相对名
            txt = new.decode("utf-8", "replace")
            changed = False
            def repl_dn(m):
                nonlocal changed
                inner = m.group(2)
                if not INLINE_PATH.search(inner):
                    return m.group(0)
                changed = True
                return m.group(1) + NEUTRAL_TARGET + m.group(3)
            txt2 = re.sub(r"(<definedName\b[^>]*>)([^<]*)(</definedName>)", repl_dn, txt)
            if changed:
                new = txt2.encode("utf-8")
        return (new, True) if new != data else (data, False)
    if name.startswith("xl/externalLinks/_rels/") and name.endswith(".rels"):
        txt = data.decode("utf-8", "replace")
        changed = False
        def repl(m):
            nonlocal changed
            inner = m.group(0)
            tm = REL_TARGET.search(inner)
            if not tm:
                return inner
            target = tm.group(2)
            if not _looks_like_path(target):
                return inner
            changed = True
            return inner[:tm.start(2)] + NEUTRAL_TARGET + inner[tm.end(2):]
        new = REL_TAG.sub(repl, txt)
        return (new.encode("utf-8"), True) if changed else (data, False)
    if (name.startswith("xl/comments") and name.endswith(".xml")) or (name.startswith("xl/persons/") and name.endswith(".xml")):
        txt = data.decode("utf-8", "replace")
        new = re.sub(r"(<author>)([^<]*)(</author>)", r"\1" + PLACEHOLDER + r"\3", txt)
        # xl/persons/person1.xml 的 displayName 也可能是人名
        new = re.sub(r"(displayName=\")([^\"]*)(\")", r"\1" + PLACEHOLDER + r"\3", new)
        return (new.encode("utf-8"), True) if new != txt else (data, False)
    return data, False


def strip_one(path):
    """清洗一个 xlsx 文件；有改动时原子替换并返回 True。损坏的 zip 抛 BadZipFile。"""
    zin = zipfile.ZipFile(path)
    items = [(i, zin.read(i.filename)) for i in zin.infolist()]
    zin.close()
    out, touched = [], False
    for info, data in items:
        new, changed = clean_member(info.filename, data)
        if changed:
            touched = True
        out.append((info, new))
    if not touched:
        return False
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info, data in out:
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            zout.writestr(zi, data)
    os.replace(tmp, path)
    return True


def xlsx_files(root):
    """递归列出 root 下所有 xlsx/xlsm（含 workspace/ 与 hidden/）。"""
    out = []
    for d, _, fs in os.walk(root):
        for f in fs:
            if f.lower().endswith((".xlsx", ".xlsm")):
                out.append(os.path.join(d, f))
    return sorted(out)


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "tasks"
    files = xlsx_files(root)
    changed = sum(1 for f in files if strip_one(f))
    print("xlsx 共 %d 个，改写元数据 %d 个（占位值：%s）" % (len(files), changed, PLACEHOLDER))
    return 0


if __name__ == "__main__":
    sys.exit(main())
