#!/usr/bin/env python3
"""单文件零依赖交互式 HTML 报告生成器（v1.3）。

输入：
  - `analyze.py --json-out` 导出的结构化 JSON；
  - 可选 `scorecard.json`（多维能力轴分与区间）。
输出：
  - 单文件、零外部 CDN 依赖、双击即可离线查看的 `report.html`。

特性：
  - 浅色 / 深色主题自动适配（`color-scheme` + `light-dark()` + `@media (prefers-color-scheme: dark)` 兜底）；
  - 响应式数据表（sticky 表头 + `@container` 窄屏卡片堆叠）；
  - 标签页切换交互式 SVG 图表（Pareto 前沿：正确率 vs 费用/本地耗时/总耗时、多维能力轴/分维度对比、工具级耗时与裁切返工）；
  - 可筛选、可搜索、可全部展开/收起的原生 `<details>` 分歧题诊断浏览器；
  - 严格防 XSS：JSON 载荷转义 `</`、DOM 仅走安全节点构建与 `Element.prototype.setHTML` 沙箱清理。
"""
import argparse
import html
import json
import math
import os
import re
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass


def _json_safe(obj):
    """NaN / ±Inf → null（审计 S-15）：JSON.parse 不认 NaN，载荷里出现一个就整页空白。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return obj


def normalize_scorecard(sc):
    """scorecard.json 把结果包在 result 里；把它摊平成页面脚本读取的形状（axes / delta / n_items ...），
    并带上多重比较校正说明。"""
    if not isinstance(sc, dict):
        return None
    if isinstance(sc.get("result"), dict):
        flat = dict(sc["result"])
        for k in ("adjust_label", "reading_note", "conf", "margin", "weighting", "notes"):
            if k in sc:
                flat[k] = sc[k]
        if isinstance(sc.get("adjust"), str):
            flat["adjust_method"] = sc["adjust"]
        return flat
    return sc


def _safe_json_script(obj):
    """安全序列化内联 JSON，防止不受信任的失败详情里的 `</script>` 或 `<!--` 破坏 HTML 结构。"""
    raw = json.dumps(_json_safe(obj), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>__TITLE__</title>
<style>
:root {
  --bg-light: #f6f8fb;
  --bg-dark: #0f141c;
  --surface-light: #ffffff;
  --surface-dark: #161d28;
  --surface-alt-light: #eef2f7;
  --surface-alt-dark: #1e2736;
  --border-light: #d7dfe9;
  --border-dark: #2c384b;
  --text-light: #142030;
  --text-dark: #e6edf7;
  --muted-light: #526277;
  --muted-dark: #94a5bc;
  --accent-light: #1d5fd6;
  --accent-dark: #6ea8ff;
  --accent-text-light: #ffffff;
  --accent-text-dark: #081529;
  --ok-light: #137333;
  --ok-dark: #5dd388;
  --ok-bg-light: #e6f4ea;
  --ok-bg-dark: #132d1e;
  --warn-light: #9a5b00;
  --warn-dark: #f7be59;
  --warn-bg-light: #fef3dc;
  --warn-bg-dark: #332611;
  --bad-light: #b3261e;
  --bad-dark: #ff8a80;
  --bad-bg-light: #fce8e6;
  --bad-bg-dark: #361818;
  --hover-light: #edf3fc;
  --hover-dark: #232f42;
  --scroll-track-light: #e6ebf2;
  --scroll-track-dark: #19212e;
  --scroll-thumb-light: #7c8ca3;
  --scroll-thumb-dark: #6d7f99;

  --bg: var(--bg-light);
  --surface: var(--surface-light);
  --surface-alt: var(--surface-alt-light);
  --border: var(--border-light);
  --text: var(--text-light);
  --muted: var(--muted-light);
  --accent: var(--accent-light);
  --accent-text: var(--accent-text-light);
  --ok: var(--ok-light);
  --ok-bg: var(--ok-bg-light);
  --warn: var(--warn-light);
  --warn-bg: var(--warn-bg-light);
  --bad: var(--bad-light);
  --bad-bg: var(--bad-bg-light);
  --hover: var(--hover-light);
  --scroll-track: var(--scroll-track-light);
  --scroll-thumb: var(--scroll-thumb-light);
  color-scheme: light dark;
  accent-color: var(--accent);
  scrollbar-color: var(--scroll-thumb) var(--scroll-track);
}

@media (prefers-color-scheme: dark) {
  :root {
    --bg: var(--bg-dark);
    --surface: var(--surface-dark);
    --surface-alt: var(--surface-alt-dark);
    --border: var(--border-dark);
    --text: var(--text-dark);
    --muted: var(--muted-dark);
    --accent: var(--accent-dark);
    --accent-text: var(--accent-text-dark);
    --ok: var(--ok-dark);
    --ok-bg: var(--ok-bg-dark);
    --warn: var(--warn-dark);
    --warn-bg: var(--warn-bg-dark);
    --bad: var(--bad-dark);
    --bad-bg: var(--bad-bg-dark);
    --hover: var(--hover-dark);
    --scroll-track: var(--scroll-track-dark);
    --scroll-thumb: var(--scroll-thumb-dark);
  }
}

@supports (color: light-dark(white, black)) {
  :root {
    --bg: light-dark(var(--bg-light), var(--bg-dark));
    --surface: light-dark(var(--surface-light), var(--surface-dark));
    --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
    --border: light-dark(var(--border-light), var(--border-dark));
    --text: light-dark(var(--text-light), var(--text-dark));
    --muted: light-dark(var(--muted-light), var(--muted-dark));
    --accent: light-dark(var(--accent-light), var(--accent-dark));
    --accent-text: light-dark(var(--accent-text-light), var(--accent-text-dark));
    --ok: light-dark(var(--ok-light), var(--ok-dark));
    --ok-bg: light-dark(var(--ok-bg-light), var(--ok-bg-dark));
    --warn: light-dark(var(--warn-light), var(--warn-dark));
    --warn-bg: light-dark(var(--warn-bg-light), var(--warn-bg-dark));
    --bad: light-dark(var(--bad-light), var(--bad-dark));
    --bad-bg: light-dark(var(--bad-bg-light), var(--bad-bg-dark));
    --hover: light-dark(var(--hover-light), var(--hover-dark));
    --scroll-track: light-dark(var(--scroll-track-light), var(--scroll-track-dark));
    --scroll-thumb: light-dark(var(--scroll-thumb-light), var(--scroll-thumb-dark));
  }
}

:root[data-theme="light"] {
  color-scheme: light;
  --bg: var(--bg-light); --surface: var(--surface-light); --surface-alt: var(--surface-alt-light);
  --border: var(--border-light); --text: var(--text-light); --muted: var(--muted-light);
  --accent: var(--accent-light); --accent-text: var(--accent-text-light);
  --ok: var(--ok-light); --ok-bg: var(--ok-bg-light);
  --warn: var(--warn-light); --warn-bg: var(--warn-bg-light);
  --bad: var(--bad-light); --bad-bg: var(--bad-bg-light); --hover: var(--hover-light);
}

:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: var(--bg-dark); --surface: var(--surface-dark); --surface-alt: var(--surface-alt-dark);
  --border: var(--border-dark); --text: var(--text-dark); --muted: var(--muted-dark);
  --accent: var(--accent-dark); --accent-text: var(--accent-text-dark);
  --ok: var(--ok-dark); --ok-bg: var(--ok-bg-dark);
  --warn: var(--warn-dark); --warn-bg: var(--warn-bg-dark);
  --bad: var(--bad-dark); --bad-bg: var(--bad-bg-dark); --hover: var(--hover-dark);
}

*, *::before, *::after { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
  line-height: 1.55;
  font-size: 15px;
}

.page { max-inline-size: 1280px; margin-inline: auto; padding: 20px clamp(14px, 3vw, 28px) 56px; }

.topbar {
  display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: flex-start; justify-content: space-between;
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px;
  margin-block-end: 18px;
}
.topbar h1 { margin: 0 0 6px; font-size: clamp(1.25rem, 2.2vw, 1.65rem); letter-spacing: -0.01em; }
.meta-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-block-start: 6px; }
.pill {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 0.82rem; padding: 2px 9px; border-radius: 999px;
  background: var(--surface-alt); border: 1px solid var(--border); color: var(--muted);
}
.pill strong { color: var(--text); font-weight: 600; }

.theme-picker { display: inline-flex; align-items: center; gap: 6px; font-size: 0.85rem; color: var(--muted); }
.theme-picker select {
  background: var(--surface-alt); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 5px 10px; font: inherit;
}

.alerts { display: grid; gap: 8px; margin-block-end: 16px; }
.alert {
  padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--warn-bg); color: var(--warn); font-size: 0.9rem;
}
.alert.info { background: var(--surface); color: var(--muted); border-inline-start: 4px solid var(--accent); }

.kpi-grid {
  display: grid; gap: 12px; margin-block-end: 20px;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
}
.kpi {
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
}
.kpi .label { font-size: 0.82rem; color: var(--muted); }
.kpi .value { font-size: 1.55rem; font-weight: 700; margin-block: 4px 2px; font-variant-numeric: tabular-nums; }
.kpi .sub { font-size: 0.82rem; color: var(--muted); }

.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  padding: 16px 18px; margin-block-end: 20px;
}
.card > h2 { margin: 0 0 12px; font-size: 1.12rem; }
.card-sub { margin: -6px 0 12px; font-size: 0.86rem; color: var(--muted); }

.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.78rem; font-weight: 600;
  white-space: nowrap;
}
.badge.ok { background: var(--ok-bg); color: var(--ok); }
.badge.warn { background: var(--warn-bg); color: var(--warn); }
.badge.bad { background: var(--bad-bg); color: var(--bad); }
.badge.neutral { background: var(--surface-alt); color: var(--muted); }

/* Responsive tables (modern-web-guidance: responsive-table) */
.table-wrapper {
  overflow: auto;
  max-inline-size: 100%;
  max-block-size: min(520px, 75vh);
  container-type: inline-size;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.table-wrapper:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

table {
  inline-size: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 0.88rem;
  font-variant-numeric: tabular-nums;
}
caption {
  text-align: start; padding: 8px 12px; font-weight: 600; font-size: 0.85rem; color: var(--muted);
  background: var(--surface-alt); border-block-end: 1px solid var(--border);
}
thead {
  position: sticky;
  inset-block-start: 0;
  z-index: 2;
}
thead th {
  background: var(--surface-alt);
  color: var(--text);
  font-weight: 600;
  text-align: start;
  padding: 9px 11px;
  border-block-end: 1px solid var(--border);
  white-space: nowrap;
}
tbody th {
  position: sticky;
  inset-inline-start: 0;
  z-index: 1;
  background: var(--surface);
  text-align: start;
  font-weight: 600;
  padding: 8px 11px;
  border-block-end: 1px solid var(--border);
  white-space: nowrap;
}
tbody td {
  padding: 8px 11px;
  border-block-end: 1px solid var(--border);
  white-space: nowrap;
}
tbody tr:hover td, tbody tr:hover th { background: var(--hover); }
tbody tr:last-child td, tbody tr:last-child th { border-block-end: 0; }
.num { text-align: end; }

@container (width < 600px) {
  table, thead, tbody, tr, th, td { display: block; }
  thead { display: none; }
  tr {
    margin: 10px;
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    background: var(--surface);
  }
  tbody th {
    position: sticky;
    inset-block-start: 0;
    z-index: 2;
    background: var(--surface-alt);
    border-block-end: 1px solid var(--border);
  }
  tbody td {
    display: flex; justify-content: space-between; gap: 12px;
    white-space: normal; text-align: end;
  }
  tbody td::before {
    font-weight: 600; color: var(--muted); text-align: start; flex-shrink: 0;
  }
  tbody td:nth-child(2)::before { content: var(--label-2) ": "; }
  tbody td:nth-child(3)::before { content: var(--label-3) ": "; }
  tbody td:nth-child(4)::before { content: var(--label-4) ": "; }
  tbody td:nth-child(5)::before { content: var(--label-5) ": "; }
  tbody td:nth-child(6)::before { content: var(--label-6) ": "; }
  tbody td:nth-child(7)::before { content: var(--label-7) ": "; }
  tbody td:nth-child(8)::before { content: var(--label-8) ": "; }
  tbody td:nth-child(9)::before { content: var(--label-9) ": "; }
  tbody td:nth-child(10)::before { content: var(--label-10) ": "; }
  tbody td:nth-child(11)::before { content: var(--label-11) ": "; }
  tbody td:nth-child(12)::before { content: var(--label-12) ": "; }
  tbody td:nth-child(13)::before { content: var(--label-13) ": "; }
}

/* Tabs (modern-web-guidance: tabs) */
.tabs { display: grid; }
.tablist {
  display: flex;
  overflow-x: auto;
  border-block-end: 1px solid var(--border);
  margin-block-end: 0;
  scroll-snap-type: inline proximity;
}
.tablist [role="tab"] {
  position: relative;
  flex: none;
  scroll-snap-align: start;
  background: transparent;
  border: 0;
  color: var(--muted);
  font: inherit;
  padding: 10px 16px;
  cursor: pointer;
  white-space: nowrap;
}
.tablist [role="tab"]:hover { color: var(--text); background: var(--hover); }
.tablist [role="tab"]:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.tablist [role="tab"][aria-selected="true"] {
  color: var(--accent);
}
.tablist [role="tab"][aria-selected="true"]::after {
  content: "";
  position: absolute;
  inset: auto 0 0;
  border-block-end: 3px solid var(--accent);
}
.tabpanels { display: grid; }
.tabpanels > [role="tabpanel"] { grid-area: 1 / 1; }
.panel-body { padding-block-start: 16px; }

.controls-row {
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-block-end: 12px;
}
.btn-group { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.btn-group button {
  border: 0; border-inline-end: 1px solid var(--border); background: var(--surface-alt); color: var(--text);
  padding: 6px 12px; font: inherit; font-size: 0.85rem; cursor: pointer;
}
.btn-group button:last-child { border-inline-end: 0; }
.btn-group button[aria-pressed="true"] { background: var(--accent); color: var(--accent-text); }

.svg-box {
  inline-size: 100%; overflow-x: auto; border: 1px solid var(--border); border-radius: 10px;
  background: var(--bg); padding: 10px;
}
.svg-box svg { display: block; max-inline-size: 100%; block-size: auto; margin-inline: auto; }
.chart-detail {
  margin-block-start: 10px; padding: 10px 12px; border-radius: 8px;
  background: var(--surface-alt); border: 1px solid var(--border); font-size: 0.88rem;
}
.legend-row { display: flex; flex-wrap: wrap; gap: 12px; margin-block: 8px 4px; font-size: 0.84rem; }
.legend-item { display: inline-flex; align-items: center; gap: 6px; }
.swatch { inline-size: 12px; block-size: 12px; border-radius: 3px; display: inline-block; }

/* Accordion (modern-web-guidance: accordion) */
.filter-bar {
  display: flex; flex-wrap: wrap; gap: 8px 10px; align-items: center; margin-block-end: 12px;
}
.filter-bar select, .filter-bar input[type="search"] {
  background: var(--surface-alt); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 10px; font: inherit; font-size: 0.88rem;
}
.filter-bar input[type="search"] { min-inline-size: 220px; flex: 1 1 220px; }
.btn {
  background: var(--surface-alt); color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 12px; font: inherit; font-size: 0.86rem; cursor: pointer;
}
.btn:hover { background: var(--hover); }
[command="--toggle-all"][aria-expanded="true"] .expand,
[command="--toggle-all"][aria-expanded="false"] .collapse { display: none; }

.accordion details {
  border: 1px solid var(--border); border-radius: 8px; margin-block-end: 8px; background: var(--surface);
}
.accordion summary {
  list-style: none;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5ch 8px;
  padding: 10px 12px;
  cursor: pointer;
  user-select: none;
}
.accordion summary::-webkit-details-marker { display: none; }
.accordion summary::before {
  content: "";
  inline-size: 0.9em;
  block-size: 0.9em;
  flex-shrink: 0;
  background-color: currentColor;
  mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M3.5 5.5L8 10l4.5-4.5' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat center / contain;
  -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M3.5 5.5L8 10l4.5-4.5' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat center / contain;
  rotate: -90deg;
}
.accordion details[open] > summary::before { rotate: 0deg; }
.accordion summary:hover { background: var(--hover); border-radius: 7px; }
@media (prefers-reduced-motion: no-preference) {
  .accordion summary::before { transition: rotate 0.2s; }
}
.accordion details::details-content {
  interpolate-size: allow-keywords;
  overflow: clip;
  contain: layout;
}
.accordion details:not([open])::details-content { block-size: 0; }
@media (prefers-reduced-motion: no-preference) {
  .accordion details::details-content {
    transition: block-size, content-visibility, display;
    transition-duration: 0.25s;
    transition-timing-function: ease-in-out;
    transition-behavior: allow-discrete;
  }
}

.dis-body {
  padding: 10px 14px 14px;
  border-block-start: 1px solid var(--border);
  background: var(--bg);
  font-size: 0.87rem;
}
.dis-grid {
  display: grid; gap: 8px 16px; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  margin-block-end: 10px;
}
.dis-kv { background: var(--surface); border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; }
.dis-kv .k { font-size: 0.76rem; color: var(--muted); }
.dis-kv .v { font-weight: 600; font-variant-numeric: tabular-nums; }
pre.code-box {
  margin: 0; padding: 10px 12px; border-radius: 6px; border: 1px solid var(--border);
  background: var(--surface); color: var(--text); overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", Menlo, monospace;
  font-size: 0.82rem; white-space: pre-wrap; word-break: break-word;
}
.mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.empty { color: var(--muted); padding: 14px; text-align: center; }
footer { margin-block-start: 28px; color: var(--muted); font-size: 0.82rem; text-align: center; }
</style>
</head>
<body>
<div class="page">
  <header class="topbar">
    <div>
      <h1 id="report-title">DSH-Bench 交互式评测报告</h1>
      <div id="meta-pills" class="meta-pills"></div>
    </div>
    <label class="theme-picker">
      <span>主题</span>
      <select id="theme-select" aria-label="切换浅色或深色主题">
        <option value="auto">跟随系统</option>
        <option value="light">浅色</option>
        <option value="dark">深色</option>
      </select>
    </label>
  </header>

  <div id="alerts" class="alerts" aria-live="polite"></div>
  <section id="kpis" class="kpi-grid" aria-label="核心指标摘要"></section>

  <section class="card" aria-labelledby="paired-heading">
    <h2 id="paired-heading">配对统计与非劣效判定</h2>
    <p id="paired-sub" class="card-sub"></p>
    <div id="paired-table-host"></div>
  </section>

  <section class="card" aria-labelledby="viz-heading">
    <h2 id="viz-heading">交互式可视化分析</h2>
    <div class="tabs">
      <div class="tablist" focusgroup="tablist nomemory" role="tablist" aria-label="分析视图切换">
        <button type="button" role="tab" id="tab-pareto" aria-selected="true" focusgroupstart>Pareto 前沿（正确率 vs 成本/耗时）</button>
        <button type="button" role="tab" id="tab-axes" aria-selected="false">多维能力轴与分维度</button>
        <button type="button" role="tab" id="tab-tools" aria-selected="false">工具级耗时与裁切返工</button>
      </div>
      <div class="tabpanels">
        <div role="tabpanel" aria-labelledby="tab-pareto" tabindex="0">
          <div class="panel-body">
            <div class="controls-row">
              <span>横轴指标：</span>
              <div class="btn-group" role="group" aria-label="Pareto 横轴选择">
                <button type="button" data-pareto-x="cost" aria-pressed="true">估算费用</button>
                <button type="button" data-pareto-x="local_h" aria-pressed="false">本地耗时（估算）</button>
                <button type="button" data-pareto-x="wall_h" aria-pressed="false">总墙钟耗时</button>
              </div>
              <span class="card-sub" style="margin:0">左上方为更优（高正确率、低消耗）；虚线连接非支配 Pareto 前沿。</span>
            </div>
            <div id="pareto-svg" class="svg-box"></div>
            <div id="pareto-detail" class="chart-detail" aria-live="polite">点击或聚焦图中任意臂节点查看明细。</div>
          </div>
        </div>
        <div role="tabpanel" aria-labelledby="tab-axes" hidden="until-found">
          <div class="panel-body">
            <div id="axes-controls" class="controls-row"></div>
            <div id="axes-svg" class="svg-box"></div>
            <div id="dims-table-host" style="margin-block-start:14px"></div>
          </div>
        </div>
        <div role="tabpanel" aria-labelledby="tab-tools" hidden="until-found">
          <div class="panel-body">
            <div class="controls-row">
              <span>工具图表指标：</span>
              <div class="btn-group" role="group" aria-label="工具指标切换">
                <button type="button" data-tool-metric="dur_s" aria-pressed="true">累计耗时 (s)</button>
                <button type="button" data-tool-metric="calls" aria-pressed="false">调用次数</button>
                <button type="button" data-tool-metric="avg_ms" aria-pressed="false">均耗时 (ms)</button>
                <button type="button" data-tool-metric="pruned" aria-pressed="false">触发裁切</button>
              </div>
            </div>
            <div id="tools-svg" class="svg-box"></div>
            <div id="diag-table-host" style="margin-block-start:14px"></div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <section class="card" aria-labelledby="overview-heading">
    <h2 id="overview-heading">各臂总览与运行健康度</h2>
    <div id="overview-table-host"></div>
    <div style="margin-block-start:14px" id="health-table-host"></div>
  </section>

  <section class="card accordion" id="disagree-accordion" aria-labelledby="disagree-heading">
    <h2 id="disagree-heading">分歧题诊断浏览器</h2>
    <div class="filter-bar">
      <select id="dis-arm" aria-label="按臂筛选"></select>
      <select id="dis-dim" aria-label="按维度筛选"></select>
      <select id="dis-dir" aria-label="按胜负方向筛选">
        <option value="all">全部方向</option>
        <option value="loss">新臂掉分 (Δ &lt; 0)</option>
        <option value="win">新臂胜出 (Δ &gt; 0)</option>
      </select>
      <input type="search" id="dis-q" placeholder="搜索题号、簇名或失败原因…" aria-label="搜索分歧题">
      <button type="button" class="btn" id="toggle-all-btn" commandfor="disagree-accordion" command="--toggle-all" aria-expanded="false">
        <span class="expand">全部展开</span>
        <span class="collapse">全部收起</span>
      </button>
      <span id="dis-count" class="pill"></span>
    </div>
    <div id="disagree-list"></div>
  </section>

  <footer id="footer"></footer>
</div>

<script id="report-data" type="application/json">__DATA_JSON__</script>
<script>
(() => {
  "use strict";
  const PAYLOAD = JSON.parse(document.getElementById("report-data").textContent || "{}");
  const DATA = PAYLOAD.report || {};
  const SC = PAYLOAD.scorecard || null;
  const META = DATA.meta || {};
  const CUR = META.currency || "¥";
  const BASE = META.base || "std";

  const PALETTE = ["#2563eb", "#ea580c", "#16a34a", "#dc2626", "#9333ea", "#0891b2", "#ca8a04", "#db2777"];
  const armNames = (DATA.overview || []).map(x => x.arm);
  const armColors = {};
  armNames.forEach((a, i) => {
    armColors[a] = a === BASE ? "#64748b" : PALETTE[i % PALETTE.length];
  });

  // 安全 DOM 辅助（modern-web-guidance: sanitize-untrusted-html）
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") node.className = String(v);
        else if (k === "text") node.textContent = String(v);
        else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
        else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? "" : String(v));
      }
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function safeSetHTML(target, markup) {
    if ("setHTML" in Element.prototype) {
      target.setHTML(String(markup), {
        sanitizer: { elements: ["span", "strong", "code", "em", "br"], attributes: ["class"] }
      });
    } else {
      target.textContent = String(markup).replace(/<[^>]*>/g, "");
    }
  }

  function svgEl(tag, attrs, ...children) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        node.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined) continue;
      node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function fmt(v, d = 1) {
    return typeof v === "number" && Number.isFinite(v) ? v.toFixed(d) : "-";
  }
  function fmtP(v) {
    if (typeof v !== "number") return "-";
    return v > 0 && v < .001 ? v.toPrecision(3) : fmt(v, 3);
  }
  function fmtSigned(v, d = 1) {
    return typeof v === "number" && Number.isFinite(v) ? (v >= 0 ? "+" : "") + v.toFixed(d) : "-";
  }

  // 1. 主题切换
  const themeSel = document.getElementById("theme-select");
  themeSel.addEventListener("change", () => {
    const val = themeSel.value;
    if (val === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", val);
  });

  // 2. 顶部元数据与告警
  const percent = v => Number((v * 100).toFixed(4));
  const confPct = percent(META.conf || 0.95);
  const decisionPct = percent(META.decision_conf ?? META.conf ?? 0.95);
  document.getElementById("report-title").textContent =
    `DSH-Bench 对比报告（基准臂 ${BASE} · ${confPct}% 置信水平）`;

  const pills = document.getElementById("meta-pills");
  const metaItems = [
    ["DSH-Bench", META.bench_version],
    ["DSH", META.dsh_version],
    ["路线", META.route],
    ["模型", META.model],
    ["套件", META.suite_filter || "全量"],
    ["平台", META.platform_filter || Object.values(META.hosts || {}).flat().filter((v, i, a) => a.indexOf(v) === i).join("/") || "unknown"],
    ["非劣界", `-${META.margin ?? 5} 分`],
  ];
  // 下游 #12：并发与 reasoning 档位写进报告头
  for (const [arm, cond] of Object.entries(META.run_conditions || {})) {
    const c = k => (cond[k] && cond[k].value) || "未记录";
    metaItems.push([`${arm} 运行条件`, `max_parallel=${c("max_parallel")} · slots_per_arm=${c("slots_per_arm")} · slot_shards=${c("slot_shards")} · reasoning=${c("reasoning_effort")}`]);
  }
  // 运行链路标注：--unverified 开跑、retry/forget 后重抽
  for (const [arm, n] of Object.entries(META.unverified || {})) {
    if (n === null) metaItems.push([`${arm} 验证状态`, "记录不完整"]);
    else if (n) metaItems.push([`${arm} 未核实`, `${n} 条 --unverified`]);
  }
  for (const [arm, r] of Object.entries(META.resampled || {})) {
    if (r === null) metaItems.push([`${arm} 重抽`, "记录不完整"]);
    else if (r && r.rows) metaItems.push([`${arm} 重抽`, `${r.rows} 格（清掉 ${r.cleared} 次）`]);
  }
  for (const [arm, names] of Object.entries(META.served_models || {})) {
    metaItems.push([arm + " 返回模型", names.join("、") || "未记录"]);
  }
  if (META.price_note) metaItems.push(["计价", META.price_note]);
  if (SC) metaItems.push(["评分卡多重比较", SC.adjust_label || "未做多重比较校正，各轴仅作描述"]);
  for (const [k, v] of metaItems) {
    if (!v) continue;
    pills.appendChild(el("span", { class: "pill" }, `${k} `, el("strong", { text: v })));
  }

  const alertsEl = document.getElementById("alerts");
  for (const n of (META.baseline_notes || [])) alertsEl.appendChild(el("div", { class: "alert info", text: n }));
  for (const w of (META.warnings || [])) alertsEl.appendChild(el("div", { class: "alert", text: "⚠ " + w }));

  // 3. KPI 摘要卡
  const kpisEl = document.getElementById("kpis");
  const paired = DATA.paired || [];
  const totalRuns = (DATA.overview || []).reduce((s, r) => s + (r.n || 0), 0);
  const rankable = !META.interim && META.same_paired_items !== false && META.same_runs !== false;
  const costRankable = rankable && META.same_billed_items !== false;
  const bestPaired = rankable && paired.slice().sort((a, b) => (b.delta_pp ?? -999) - (a.delta_pp ?? -999))[0];
  const cheapest = costRankable && paired.filter(p => typeof p.cost_ratio === "number").sort((a, b) => a.cost_ratio - b.cost_ratio)[0];
  const totalPruned = Object.values(DATA.diagnostics || {}).reduce((s, d) => s + (d.pruned_count || 0), 0);
  const totalReread = Object.values(DATA.diagnostics || {}).reduce((s, d) => s + (d.reread_after_prune || 0), 0);
  const totalRealComp = Object.values(DATA.diagnostics || {}).reduce((s, d) => s + (d.real_comp_events || 0), 0);

  const kpiCards = [
    {
      label: bestPaired ? "配对题数（独立簇）" : "总运行数",
      value: bestPaired ? `${bestPaired.n_items}（${bestPaired.n_clusters} 簇）` : `${totalRuns} 运行`,
      sub: bestPaired ? `${bestPaired.arm} vs ${BASE}` : `共 ${armNames.length} 个臂`,
    },
    {
      label: "最高相对正确率 Δ",
      value: bestPaired ? `${bestPaired.delta_display ?? fmtSigned(bestPaired.delta_pp, 1)} 分` : "-",
      sub: bestPaired ? `${bestPaired.arm} vs ${BASE} · 非劣效：${bestPaired.non_inferior}` : (rankable ? "尚无配对臂" : "覆盖不同，不作排名"),
    },
    {
      label: "最低费用比（÷基准）",
      value: cheapest ? `×${cheapest.cost_ratio_display ?? fmt(cheapest.cost_ratio, 2)}` : "-",
      sub: cheapest ? `${cheapest.arm} · token 比 ×${cheapest.tok_ratio_display ?? fmt(cheapest.tok_ratio, 2)}` : (costRankable ? "无记账对比数据" : "费用样本不同，不作排名"),
    },
    {
      label: "工具裁切 / 返工 / 真实压缩",
      value: `${totalPruned} / ${totalReread} / ${totalRealComp}`,
      sub: totalPruned ? `裁切后返工率 ${Math.round(totalReread / totalPruned * 100)}%` : "事件流未观测到裁切触发",
    },
  ];
  for (const k of kpiCards) {
    kpisEl.appendChild(el("div", { class: "kpi" },
      el("div", { class: "label", text: k.label }),
      el("div", { class: "value", text: k.value }),
      el("div", { class: "sub", text: k.sub })
    ));
  }

  // 4. 响应式表格构建器（modern-web-guidance: responsive-table）
  function buildTable(id, captionText, headers, rows) {
    const capId = id + "-cap";
    const tbl = el("table");
    headers.forEach((h, idx) => {
      if (idx > 0) tbl.style.setProperty(`--label-${idx + 1}`, JSON.stringify(h));
    });
    tbl.appendChild(el("caption", { id: capId, text: captionText }));
    const thead = el("thead", null, el("tr", null, headers.map((h, i) => el("th", { scope: "col", text: h, class: i > 0 ? "num" : "" }))));
    const tbody = el("tbody");
    for (const r of rows) {
      const tr = el("tr");
      r.forEach((cell, i) => {
        const tag = i === 0 ? "th" : "td";
        const attrs = i === 0 ? { scope: "row" } : { class: cell && cell.align === "left" ? "" : "num" };
        if (cell instanceof Node) tr.appendChild(el(tag, attrs, cell));
        else if (cell && typeof cell === "object" && "node" in cell) tr.appendChild(el(tag, attrs, cell.node));
        else tr.appendChild(el(tag, attrs, String(cell ?? "-")));
      });
      tbody.appendChild(tr);
    }
    tbl.append(thead, tbody);
    return el("div", { tabindex: "0", role: "region", "aria-labelledby": capId, class: "table-wrapper" }, tbl);
  }

  // 配对比较表
  const pairedSub = document.getElementById("paired-sub");
  safeSetHTML(pairedSub, `主终点：配对 Δ正确率，按题配对与独立簇重抽（${META.primary_adjust === "bonferroni" ? `整组 ${confPct}%，${META.comparison_count} 个候选臂 Bonferroni 校正后各 ` : ""}${decisionPct}% CI，非劣效界限 -${META.margin ?? 5} 分；配对题 ≥ ${META.min_items ?? 30}、独立簇 ≥ ${META.min_clusters ?? 10} 才下结论）。其余列为描述性，费用与 token 仅使用两臂遍次对齐且各遍均记账的题。`);
  const pairedHost = document.getElementById("paired-table-host");
  if (paired.length) {
    const pRows = paired.map(p => {
      const niText = String(p.non_inferior || "-");
      const inconclusive = ["仅题级", "样本不足", "独立簇不足", "不下结论"].some(label => niText.includes(label));
      const niCls = niText === "是" ? "ok" : (inconclusive ? "warn" : "bad");
      return [
        p.arm,
        `${p.n_items} (${p.n_clusters})`,
        p.delta_display ?? fmtSigned(p.delta_pp, 1),
        p.item_ci_display ?? `[${fmtSigned(p.item_ci[0], 1)}, ${fmtSigned(p.item_ci[1], 1)}]`,
        p.cluster_ci_display ?? `[${fmtSigned(p.cluster_ci[0], 1)}, ${fmtSigned(p.cluster_ci[1], 1)}]`,
        el("span", { class: `badge ${niCls}`, text: niText }),
        `${p.mcnemar_b}/${p.mcnemar_c}, p=${p.mcnemar_p_display ?? fmtP(p.mcnemar_p)}`,
        p.cost_n_items ?? "-",
        p.tok_display ?? `${fmt(p.tok_ratio, 2)} [${fmt(p.tok_ci[0], 2)}, ${fmt(p.tok_ci[1], 2)}]`,
        p.cost_display ?? `${fmt(p.cost_ratio, 2)} [${fmt(p.cost_ci[0], 2)}, ${fmt(p.cost_ci[1], 2)}]`,
        p.cost_nocache_display ?? fmt(p.cost_nocache_ratio, 2),
        p.wall_n_items ?? "-",
        p.wall_display ?? fmt(p.wall_ratio, 2),
        (p.power?.skipped ? "样本太小" : (p.power?.power_display ?? (paired.length === 1 ? DATA.power?.power_display : null) ?? fmt(p.power?.power ?? (paired.length === 1 ? DATA.power?.power : null), 2))),
      ];
    });
    pairedHost.appendChild(buildTable(
      "paired-tbl",
      `与基准臂 ${BASE} 的配对统计比较`,
      ["臂", "配对题(簇)", "Δ正确率(分)", `题级 ${decisionPct}%CI`, `簇级 ${decisionPct}%CI`, "非劣效?", "按独立簇符号检验 b/c, p", "记账配对题", "Token 比 [CI]", "费用比 [CI]", "无缓存费用比", "耗时配对题", "耗时比", "估计功效(近似)"],
      pRows
    ));
    const counts = paired.filter(p => p.outcomes).map(p => {
      const o = p.outcomes;
      return [p.arm, o.n, o.both_perfect, o.both_zero, o.mixed_tie, o.higher, o.lower];
    });
    if (counts.length) {
      pairedHost.appendChild(buildTable("paired-outcomes", "遍次对齐题的通过率分布",
        ["候选臂", "对齐题", "双方全对", "双方全错", "同率且部分通过", "候选更高", "基准更高"], counts));
      pairedHost.appendChild(el("p", { class: "muted", text: "同分题保留在主终点。大量同分时，窄区间也可能来自题库区分度不足。"}));
    }
  } else {
    pairedHost.appendChild(el("div", { class: "empty", text: "当前仅包含基准臂或暂无可配对结果。" }));
  }

  // 总览与健康度表
  function fmtTokM(v) {
    return typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(2)}M` : "-";
  }
  function fmtCostCov(v, digits, o) {
    if (!(typeof v === "number" && Number.isFinite(v))) return "-";
    return o.cost_partial ? `${v.toFixed(digits)} (已知 ${o.usage_ok}/${o.n})` : v.toFixed(digits);
  }
  const ovHost = document.getElementById("overview-table-host");
  ovHost.appendChild(buildTable(
    "overview-tbl",
    "各臂运行总览",
    ["臂", "次数", "正确率", "记账覆盖", "命中 tok", "普通输入 tok", "5 分钟写入 tok", "1 小时写入 tok", "输出 tok", `费用 ${CUR}`, "耗时 h", "工具调用", "API 请求", `单对费用 ${CUR}`, "输出占比"],
    (DATA.overview || []).map(o => [
      o.arm, o.n, o.acc_display ?? `${fmt(o.acc_pct, 1)}%`, `${o.usage_ok ?? o.n}/${o.n}`,
      o.hit_m_display ?? fmtTokM(o.hit_m), o.miss_m_display ?? fmtTokM(o.miss_m),
      o.write_5m_m_display ?? fmtTokM(o.write_5m_m), o.write_1h_m_display ?? fmtTokM(o.write_1h_m),
      o.out_m_display ?? fmtTokM(o.out_m),
      o.cost_display ?? fmtCostCov(o.cost, 2, o),
      o.wall_display ?? (o.wall_ok < o.n ? `- (${o.wall_ok}/${o.n})` : fmt(o.wall_h, 2)),
      o.tool_calls, o.requests,
      o.cost_per_correct_display ?? fmtCostCov(o.cost_per_correct, 4, o),
      o.output_cost_pct_display ?? (typeof o.output_cost_pct === "number" && Number.isFinite(o.output_cost_pct) ? `${fmt(o.output_cost_pct, 0)}%` : "-")
    ])
  ));

  const hlHost = document.getElementById("health-table-host");
  hlHost.appendChild(buildTable(
    "health-tbl",
    "运行健康度核查",
    ["臂", "正常结束", "超时", "非零退出", "判分报错", "待评", "疑似偷看", "缺记账", "其他排除", "其中低信任"],
    (DATA.health || []).map(h => [
      h.arm, h.ok, h.timeout, h.exit_nonzero, h.grader_error, h.pending ?? "-",
      h.leak_suspect ? el("span", { class: "badge bad", text: String(h.leak_suspect) }) : "0",
      h.usage_missing, h.blocked, h.low_trust ?? "-"
    ])
  ));

  // 5. Tabs 交互（modern-web-guidance: tabs）
  const tablist = document.querySelector(".tablist");
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  const panels = Array.from(document.querySelectorAll('.tabpanels > [role="tabpanel"]'));

  function selectTab(tab, moveFocus = false) {
    const idx = tabs.indexOf(tab);
    if (idx < 0) return;
    tabs.forEach((t, i) => {
      const active = i === idx;
      t.setAttribute("aria-selected", active ? "true" : "false");
      t.toggleAttribute("focusgroupstart", active);
      const p = panels[i];
      if (active) {
        p.hidden = false;
        p.setAttribute("tabindex", "0");
      } else {
        p.hidden = "until-found";
        p.removeAttribute("tabindex");
      }
    });
    if (moveFocus) tab.focus();
    try { tab.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch (_) {}
  }

  tabs.forEach((t, idx) => {
    t.addEventListener("click", () => selectTab(t));
    t.addEventListener("focus", () => selectTab(t));
    // 缺少原生 focusgroup 时的键盘回退（选择跟随焦点）
    t.addEventListener("keydown", e => {
      if (Object.hasOwn(HTMLElement.prototype, "focusGroup")) return;
      let next = null;
      if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
      else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
      else if (e.key === "Home") next = tabs[0];
      else if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) { e.preventDefault(); selectTab(next, true); }
    });
  });

  // find-in-page 打开隐藏 tabpanel 时自动同步 tab 状态
  document.addEventListener("beforematch", e => {
    const panel = e.target.closest?.('[role="tabpanel"]');
    if (!panel) return;
    const id = panel.getAttribute("aria-labelledby");
    const tab = id && document.getElementById(id);
    if (tab) selectTab(tab);
  });

  // 6. Tab 1: Pareto 前沿 SVG
  let paretoX = "cost";
  const paretoPts = (DATA.overview || []).map(o => {
    const dg = (DATA.diagnostics || {})[o.arm] || {};
    return {
      arm: o.arm,
      acc: o.acc_pct, accDisplay: o.acc_display ?? `${fmt(o.acc_pct, 1)}%`,
      cost: typeof o.cost === "number" && Number.isFinite(o.cost) ? o.cost : null,
      costDisplay: o.cost_display ?? null,
      cost_partial: !!o.cost_partial,
      usage_ok: o.usage_ok ?? (o.n - (o.usage_missing || 0)),
      timed_runs: dg.timed_runs ?? null,
      local_h: dg.has_api_timing && dg.timed_runs === o.n ? dg.local_h : null,
      localDisplay: dg.has_api_timing && dg.timed_runs === o.n ? (dg.display?.local_h ?? null) : null,
      wall_h: o.wall_ok < o.n ? null : o.wall_h,
      wallDisplay: o.wall_display ?? null,
      wall_ok: o.wall_ok ?? null,
      n: o.n,
      turns_p50: dg.turns_p50,
      turnsP50Display: dg.display?.turns_p50 ?? null,
      pruned: dg.pruned_count || 0,
      reread: dg.reread_after_prune || 0,
    };
  });

  function computePareto(pts, xKey) {
    // 最小化 x，最大化 acc
    const sorted = pts.slice().sort((a, b) => a[xKey] - b[xKey] || b.acc - a.acc);
    const frontier = [];
    let bestY = -Infinity;
    for (const p of sorted) {
      if (p.acc > bestY || (p.acc === bestY && p[xKey] === frontier[frontier.length - 1]?.[xKey])) {
        frontier.push(p);
        bestY = Math.max(bestY, p.acc);
      }
    }
    return frontier;
  }

  function renderPareto() {
    const host = document.getElementById("pareto-svg");
    const detailBox = document.getElementById("pareto-detail");
    host.replaceChildren();
    if (META.same_runs === false) {
      host.appendChild(el("div", {class: "empty", text: "运行题目、遍次或评分标准不同，不能把总费用和总用时放在同一条 Pareto 前沿上比较。请看逐臂配对表。"}));
      detailBox.textContent = "";
      return;
    }
    const eligible = p => Number.isFinite(p[paretoX])
      && (paretoX !== "cost" || (!p.cost_partial && p.usage_ok === p.n));
    const plotPts = paretoPts.filter(eligible);
    const skippedPts = paretoPts.filter(p => !eligible(p));
    const skipNote = paretoX === "cost" && skippedPts.length
      ? `（已跳过缺完整记账臂：${skippedPts.map(p => `${p.arm} ${p.usage_ok}/${p.n}`).join("、")}）`
      : paretoX === "local_h" && skippedPts.length
      ? `（已跳过计时不完整的臂：${skippedPts.map(p => `${p.arm} ${p.timed_runs ?? "?"}/${p.n}`).join("、")}）`
      : paretoX === "wall_h" && skippedPts.length
      ? `（已跳过墙钟不完整的臂：${skippedPts.map(p => `${p.arm} ${p.wall_ok ?? "?"}/${p.n}`).join("、")}）`
      : "";
    if (!plotPts.length) {
      const msg = paretoX === "cost"
        ? "当前各臂均缺少完整 token 记账，已跳过费用 Pareto 图（请切换到本地工具耗时或总墙钟耗时视图）。"
        : "暂无可绘制数据。";
      host.appendChild(el("div", { class: "empty", text: msg }));
      detailBox.textContent = skipNote;
      return;
    }
    const W = 760, H = 360, ml = 68, mr = 32, mt = 24, mb = 52;
    const pw = W - ml - mr, ph = H - mt - mb;
    const xs = plotPts.map(p => p[paretoX]);
    const ys = plotPts.map(p => p.acc);
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const padX = (maxX - minX) * 0.16 || Math.max(maxX * 0.2, 0.1);
    const x0 = Math.max(0, minX - padX), x1 = maxX + padX;
    const y0 = Math.max(0, Math.floor((Math.min(...ys) - 8) / 5) * 5);
    const y1 = Math.min(100, Math.ceil((Math.max(...ys) + 8) / 5) * 5);
    const sx = v => ml + ((v - x0) / Math.max(x1 - x0, 1e-9)) * pw;
    const sy = v => mt + ph - ((v - y0) / Math.max(y1 - y0, 1e-9)) * ph;

    const xLabel = paretoX === "cost" ? `估算总费用 (${CUR}) ← 越低越省`
      : (paretoX === "local_h" ? "本地耗时估算 (h) ← 越低越快" : "总墙钟耗时 (h) ← 越低越快");

    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Pareto 前沿图：正确率对比${xLabel}` },
      svgEl("title", null, "Pareto 前沿：正确率 vs 消耗"),
      svgEl("desc", null, "散点展示各对照臂的正确率与成本或耗时权衡，虚线连接非支配 Pareto 前沿。")
    );

    // 网格与刻度
    for (let i = 0; i <= 5; i++) {
      const yv = y0 + (y1 - y0) * i / 5;
      const y = sy(yv);
      svg.appendChild(svgEl("line", { x1: ml, y1: y, x2: W - mr, y2: y, stroke: "var(--border)", "stroke-dasharray": "3 3" }));
      svg.appendChild(svgEl("text", { x: ml - 10, y: y + 4, "text-anchor": "end", fill: "var(--muted)", "font-size": 11 }, `${yv.toFixed(0)}%`));
    }
    for (let i = 0; i <= 5; i++) {
      const xv = x0 + (x1 - x0) * i / 5;
      const x = sx(xv);
      svg.appendChild(svgEl("line", { x1: x, y1: mt, x2: x, y2: H - mb, stroke: "var(--border)", "stroke-dasharray": "3 3" }));
      svg.appendChild(svgEl("text", { x, y: H - mb + 18, "text-anchor": "middle", fill: "var(--muted)", "font-size": 11 }, xv.toFixed(2)));
    }
    svg.appendChild(svgEl("line", { x1: ml, y1: H - mb, x2: W - mr, y2: H - mb, stroke: "var(--muted)" }));
    svg.appendChild(svgEl("line", { x1: ml, y1: mt, x2: ml, y2: H - mb, stroke: "var(--muted)" }));
    svg.appendChild(svgEl("text", { x: ml + pw / 2, y: H - 12, "text-anchor": "middle", fill: "var(--text)", "font-size": 12 }, xLabel));
    svg.appendChild(svgEl("text", {
      x: 18, y: mt + ph / 2, "text-anchor": "middle", fill: "var(--text)", "font-size": 12,
      transform: `rotate(-90 18 ${mt + ph / 2})`
    }, "正确率 (%) ↑ 越高越好"));

    // 基准参考十字线（仅当基准臂当前横轴有有效数值时绘制）
    const bp = plotPts.find(p => p.arm === BASE);
    if (bp) {
      svg.appendChild(svgEl("line", { x1: sx(bp[paretoX]), y1: mt, x2: sx(bp[paretoX]), y2: H - mb, stroke: "var(--muted)", "stroke-dasharray": "5 4", opacity: 0.7 }));
      svg.appendChild(svgEl("line", { x1: ml, y1: sy(bp.acc), x2: W - mr, y2: sy(bp.acc), stroke: "var(--muted)", "stroke-dasharray": "5 4", opacity: 0.7 }));
    }

    // Pareto 前沿连线
    const frontier = computePareto(plotPts, paretoX);
    if (frontier.length >= 2) {
      const d = frontier.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p[paretoX]).toFixed(1)},${sy(p.acc).toFixed(1)}`).join(" ");
      svg.appendChild(svgEl("path", { d, fill: "none", stroke: "var(--accent)", "stroke-width": 2.2, "stroke-dasharray": "6 4" }));
    }

    detailBox.textContent = `点击或聚焦图中任意臂节点查看明细。${skipNote}`;

    const showDetail = p => {
      const onF = frontier.some(f => f.arm === p.arm) ? "（Pareto 非支配前沿）" : "";
      const costStr = p.cost == null ? "-" : `${CUR}${p.costDisplay ?? (fmt(p.cost, 2) + (p.cost_partial ? ` (已知 ${p.usage_ok}/${p.n})` : ""))}`;
      const localStr = p.local_h == null ? "-" : `${p.localDisplay ?? fmt(p.local_h, 2)}h`;
      const wallStr = p.wall_h == null ? "-" : `${p.wallDisplay ?? fmt(p.wall_h, 2)}h`;
      const turnsStr = p.turnsP50Display ?? fmt(p.turns_p50, 0);
      detailBox.textContent = `臂 ${p.arm}${onF}：正确率 ${p.accDisplay}（n=${p.n}）｜费用 ${costStr}｜本地耗时 ${localStr}｜总耗时 ${wallStr}｜中位轮次 ${turnsStr}｜裁切 ${p.pruned} 次（返工 ${p.reread}）${skipNote}`;
    };

    const placedLabels = [];
    for (const p of plotPts) {
      const cx = sx(p[paretoX]), cy = sy(p.acc);
      const onF = frontier.some(f => f.arm === p.arm);
      const g = svgEl("g", { tabindex: "0", role: "button", "aria-label": `${p.arm}: 正确率 ${p.accDisplay}`, style: "cursor:pointer" });
      if (onF) {
        g.appendChild(svgEl("circle", { cx, cy, r: 12, fill: "none", stroke: armColors[p.arm], "stroke-width": 1.6, opacity: 0.55 }));
      }
      g.appendChild(svgEl("circle", { cx, cy, r: 7, fill: armColors[p.arm], stroke: "var(--surface)", "stroke-width": 2 }));
      let ly = cy + 4;
      for (const prev of placedLabels) {
        if (Math.abs(cx - prev.x) < 110 && Math.abs(ly - prev.y) < 15) ly = prev.y - 16;
      }
      ly = Math.max(mt + 12, Math.min(H - mb - 6, ly));
      placedLabels.push({ x: cx, y: ly });
      const lx = cx > W - mr - 120 ? cx - 11 : cx + 11;
      const anchor = cx > W - mr - 120 ? "end" : "start";
      g.appendChild(svgEl("text", { x: lx, y: ly, "text-anchor": anchor, fill: "var(--text)", "font-size": 12, "font-weight": 600 }, `${p.arm} (${p.accDisplay})`));
      g.addEventListener("click", () => showDetail(p));
      g.addEventListener("focus", () => showDetail(p));
      g.addEventListener("mouseenter", () => showDetail(p));
      svg.appendChild(g);
    }
    host.appendChild(svg);
  }

  document.querySelectorAll("[data-pareto-x]").forEach(btn => {
    btn.addEventListener("click", () => {
      paretoX = btn.getAttribute("data-pareto-x");
      document.querySelectorAll("[data-pareto-x]").forEach(b => b.setAttribute("aria-pressed", String(b === btn)));
      renderPareto();
    });
  });
  renderPareto();

  // 7. Tab 2: 多维能力轴与分维度对比
  function renderAxes() {
    const svgHost = document.getElementById("axes-svg");
    const dimHost = document.getElementById("dims-table-host");
    const ctrlHost = document.getElementById("axes-controls");
    svgHost.replaceChildren();
    dimHost.replaceChildren();
    ctrlHost.replaceChildren();

    const legend = el("div", { class: "legend-row" });
    for (const a of armNames) {
      legend.appendChild(el("span", { class: "legend-item" }, el("span", { class: "swatch", style: { background: armColors[a] } }), a));
    }
    ctrlHost.appendChild(legend);

    // 优先使用 scorecard 能力轴；否则退回 dimensions
    let labels = [];
    let series = {};
    let seriesLabels = {};
    if (SC && SC.axes && Object.keys(SC.axes).length) {
      const firstArm = Object.keys(SC.axes)[0];
      labels = Object.keys(SC.axes[firstArm] || {});
      for (const a of armNames) {
        if (SC.axes[a]) {
          series[a] = labels.map(l => SC.axes[a][l] ?? 0);
          seriesLabels[a] = labels.map(l => (SC.axes_display?.[a]?.[l] != null ? `${SC.axes_display[a][l]}%` : null));
        }
      }
    } else if (META.scorecard_n_items !== 0 && (DATA.dimensions || []).length) {
      labels = DATA.dimensions.map(d => d.dimension);
      for (const a of armNames) {
        series[a] = DATA.dimensions.map(d => (d.arms[a] ? d.arms[a].acc_pct : null));
        seriesLabels[a] = DATA.dimensions.map(d => (d.arms[a] ? (d.arms[a].acc_1f_display ?? null) : null));
      }
    }

    const activeArms = Object.keys(series);
    if (labels.length && activeArms.length) {
      const rowH = Math.max(30, activeArms.length * 16 + 12);
      const W = 760, ml = 128, mr = 56, mt = 20, mb = 32;
      const H = mt + mb + labels.length * rowH;
      const pw = W - ml - mr;
      const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "多维能力轴正确率分组条形图" },
        svgEl("title", null, "多维能力轴得分对比")
      );
      for (let t = 0; t <= 100; t += 20) {
        const x = ml + (t / 100) * pw;
        svg.appendChild(svgEl("line", { x1: x, y1: mt, x2: x, y2: H - mb, stroke: "var(--border)", "stroke-dasharray": "3 3" }));
        svg.appendChild(svgEl("text", { x, y: H - 10, "text-anchor": "middle", fill: "var(--muted)", "font-size": 11 }, `${t}%`));
      }
      const bh = Math.min(14, (rowH - 10) / activeArms.length);
      labels.forEach((lb, ri) => {
        const yTop = mt + ri * rowH;
        const nTag = SC && SC.n_items && SC.n_items[lb] ? ` (n=${SC.n_items[lb]})` : "";
        svg.appendChild(svgEl("text", { x: ml - 10, y: yTop + rowH / 2 + 4, "text-anchor": "end", fill: "var(--text)", "font-size": 12 }, lb + nTag));
        activeArms.forEach((a, ai) => {
          if (series[a][ri] == null) return;
          const val = Math.max(0, Math.min(100, Number(series[a][ri])));
          const y = yTop + 5 + ai * (bh + 2);
          const w = (val / 100) * pw;
          svg.appendChild(svgEl("rect", { x: ml, y, width: Math.max(1, w), height: bh, rx: 3, fill: armColors[a] }));
          const lbl = seriesLabels[a]?.[ri] ?? `${val.toFixed(1)}%`;
          svg.appendChild(svgEl("text", { x: ml + w + 5, y: y + bh - 2, fill: "var(--muted)", "font-size": 10.5 }, lbl));
        });
      });
      svgHost.appendChild(svg);

      // 若有 scorecard 的 Δ 置信区间，额外绘制相对基准分差 + 非劣效红线图
      if (SC && SC.delta && Object.keys(SC.delta).length) {
        const dArms = Object.keys(SC.delta).filter(a => labels.some(l => Array.isArray(SC.delta[a]?.[l]?.[1])));
        if (dArms.length) {
          const margin = Number(META.margin ?? 5);
          const allVals = [-margin, 0];
          for (const a of dArms) for (const l of labels) {
            const it = SC.delta[a]?.[l];
            if (Array.isArray(it) && Array.isArray(it[1])) allVals.push(it[0], it[1][0], it[1][1]);
          }
          const loX = Math.min(-margin - 5, Math.floor((Math.min(...allVals) - 4) / 5) * 5);
          const hiX = Math.max(5, Math.ceil((Math.max(...allVals) + 4) / 5) * 5);
          const dRowH = Math.max(26, dArms.length * 14 + 12);
          const dH = mt + mb + labels.length * dRowH;
          const dsx = v => ml + ((v - loX) / Math.max(hiX - loX, 1e-9)) * pw;
          const dsvg = svgEl("svg", { viewBox: `0 0 ${W} ${dH}`, style: "margin-top:12px", role: "img", "aria-label": `各能力轴相对 ${BASE} 的分差与 ${((SC.adjust && SC.adjust.delta_conf) ? (SC.adjust.delta_conf * 100).toFixed(1) : 95)}% 置信区间（${SC.adjust_label || "未做多重比较校正"}）` },
            svgEl("title", null, `相对 ${BASE} 的能力轴分差`)
          );
          const step = (hiX - loX) > 60 ? 20 : 10;
          for (let t = Math.ceil(loX / step) * step; t <= hiX; t += step) {
            const x = dsx(t);
            dsvg.appendChild(svgEl("line", { x1: x, y1: mt, x2: x, y2: dH - mb, stroke: t === 0 ? "var(--text)" : "var(--border)", "stroke-dasharray": t === 0 ? null : "3 3" }));
            dsvg.appendChild(svgEl("text", { x, y: dH - 10, "text-anchor": "middle", fill: "var(--muted)", "font-size": 11 }, `${t >= 0 ? "+" : ""}${t}`));
          }
          const mx = dsx(-margin);
          dsvg.appendChild(svgEl("line", { x1: mx, y1: mt, x2: mx, y2: dH - mb, stroke: "var(--bad)", "stroke-width": 1.6, "stroke-dasharray": "4 3" }));
          dsvg.appendChild(svgEl("text", { x: mx - 4, y: mt + 11, "text-anchor": "end", fill: "var(--bad)", "font-size": 10.5 }, `非劣界 -${margin}`));
          labels.forEach((lb, ri) => {
            const yTop = mt + ri * dRowH;
            dsvg.appendChild(svgEl("text", { x: ml - 10, y: yTop + dRowH / 2 + 4, "text-anchor": "end", fill: "var(--text)", "font-size": 12 }, lb));
            dArms.forEach((a, ai) => {
              const it = SC.delta[a]?.[lb];
              if (!Array.isArray(it) || !Array.isArray(it[1])) return;
              const y = yTop + 10 + ai * 13;
              const x0 = dsx(it[1][0]), x1 = dsx(it[1][1]), xm = dsx(it[0]);
              dsvg.appendChild(svgEl("line", { x1: x0, y1: y, x2: x1, y2: y, stroke: armColors[a], "stroke-width": 2 }));
              dsvg.appendChild(svgEl("circle", { cx: xm, cy: y, r: 4, fill: armColors[a] }));
            });
          });
          svgHost.appendChild(dsvg);
        }
      }
    } else {
      svgHost.appendChild(el("div", { class: "empty", text: "暂无多维能力轴数据。" }));
    }

    if ((DATA.dimensions || []).length) {
      dimHost.appendChild(buildTable(
        "dims-tbl",
        "分维度正确率与费用",
        ["维度", ...armNames.map(a => `${a} 正确率 / 费用${CUR}`)],
        DATA.dimensions.map(d => [
          d.dimension,
          ...armNames.map(a => {
            const x = d.arms[a];
            if (!x) return "-";
            const cs = x.cost_display ?? (typeof x.cost === "number" && Number.isFinite(x.cost)
              ? (x.cost_partial ? `${fmt(x.cost, 2)} (${x.usage_ok}/${x.n})` : fmt(x.cost, 2))
              : "-");
            return `${x.acc_display ?? (fmt(x.acc_pct, 1) + "%")} / ${cs}`;
          })
        ])
      ));
    }
  }
  renderAxes();

  // 8. Tab 3: 工具级耗时与裁切返工归因
  let toolMetric = "dur_s";
  function renderTools() {
    const svgHost = document.getElementById("tools-svg");
    const diagHost = document.getElementById("diag-table-host");
    svgHost.replaceChildren();
    diagHost.replaceChildren();

    const diagMap = DATA.diagnostics || {};
    const toolTotals = new Map();
    for (const a of armNames) {
      const ts = (diagMap[a] || {}).tool_stats || {};
      for (const [tn, info] of Object.entries(ts)) {
        toolTotals.set(tn, (toolTotals.get(tn) || 0) + Number(info[toolMetric] || 0));
      }
    }
    const topTools = Array.from(toolTotals.entries()).sort((a, b) => b[1] - a[1]).slice(0, 10).map(x => x[0]);
    if (topTools.length) {
      const maxVal = Math.max(1e-6, ...topTools.flatMap(tn => armNames.map(a => Number((((diagMap[a] || {}).tool_stats || {})[tn] || {})[toolMetric] || 0))));
      const rowH = Math.max(28, armNames.length * 16 + 10);
      const W = 760, ml = 132, mr = 72, mt = 18, mb = 28;
      const H = mt + mb + topTools.length * rowH;
      const pw = W - ml - mr;
      const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "分工具耗时与调用归因条形图" },
        svgEl("title", null, "工具级归因对比")
      );
      const bh = Math.min(14, (rowH - 8) / Math.max(armNames.length, 1));
      topTools.forEach((tn, ri) => {
        const yTop = mt + ri * rowH;
        svg.appendChild(svgEl("text", { x: ml - 10, y: yTop + rowH / 2 + 4, "text-anchor": "end", fill: "var(--text)", "font-size": 12, class: "mono" }, tn));
        armNames.forEach((a, ai) => {
          const tsObj = ((diagMap[a] || {}).tool_stats || {})[tn] || {};
          const val = Number(tsObj[toolMetric] || 0);
          const y = yTop + 4 + ai * (bh + 2);
          const w = (val / maxVal) * pw;
          svg.appendChild(svgEl("rect", { x: ml, y, width: val > 0 ? Math.max(2, w) : 0, height: bh, rx: 3, fill: armColors[a] }));
          if (val > 0) {
            const txt = toolMetric === "calls" || toolMetric === "pruned"
              ? String(Math.round(val))
              : (toolMetric === "dur_s" ? (tsObj.dur_s_display ?? fmt(val, 2)) : (tsObj.avg_ms_display ?? fmt(val, 1)));
            svg.appendChild(svgEl("text", { x: ml + w + 5, y: y + bh - 2, fill: "var(--muted)", "font-size": 10.5 }, `${a}: ${txt}`));
          }
        });
      });
      svgHost.appendChild(svg);
    } else {
      svgHost.appendChild(el("div", { class: "empty", text: "事件流中暂无工具级明细（旧版日志、未保存事件的基线快照，或未触发工具）。" }));
    }

    diagHost.appendChild(buildTable(
      "diag-tbl",
      "插件诊断与工具/裁切/压缩归因",
      ["臂", "轮次 P50/P90", "工具/轮", "多调用响应 / 工具响应", "首轮/峰值上下文", "代理早压缩", "事件工具调用(错)", "事件工具耗时 s", "裁切(返工率)", "真实压缩(s)", "LLM 重试"],
      armNames.map(a => {
        const d = diagMap[a] || {};
        const disp = d.display || {};
        const batches = d.tool_turns ? d.multi_tool_turns + " / " + d.tool_turns : "—";
        const turnsTxt = disp.turns_p50_p90 ?? `${fmt(d.turns_p50, 0)}/${fmt(d.turns_p90, 0)}`;
        const tptTxt = disp.tools_per_turn ?? fmt(d.tools_per_turn, 2);
        const ctxTxt = disp.first_peak_k ?? `${fmt((d.first_p50 || 0) / 1e3, 1)}k / ${fmt((d.peak_p50 || 0) / 1e3, 1)}k`;
        const pc = disp.comp ?? (d.comp_n ? `${d.comp_n}${d.comp_acc != null ? ` (${Math.round(d.comp_acc * 100)}%)` : ""}` : "0");
        if (d.events_unavailable) {
          const na = "快照未保存";
          return [a, turnsTxt, tptTxt, batches, ctxTxt, pc, na, na, na, na, na];
        }
        const pr = disp.reread ?? (d.pruned_count ? `${d.pruned_count} (${Math.round((d.reread_rate || 0) * 100)}%)` : "0");
        const rc = disp.real_comp ?? (d.real_comp_events ? `${d.real_comp_events} (${fmt(d.real_comp_dur_s, 1)}s)` : "0");
        return [
          a,
          turnsTxt,
          tptTxt,
          batches,
          ctxTxt,
          pc,
          `${d.ev_tool_calls || 0} (${d.ev_tool_errors || 0})`,
          disp.ev_tool_dur_s ?? fmt(d.ev_tool_dur_s, 2),
          pr,
          rc,
          d.llm_retries || 0,
        ];
      })
    ));
    diagHost.appendChild(el("p", { class: "muted", text: "多调用响应指一条完整的 2xx 工具响应中至少有两个调用。该比例无法证明并发执行，PTC 单次调用也可能内部并发。无可用观测时显示 —。" }));
  }
  document.querySelectorAll("[data-tool-metric]").forEach(btn => {
    btn.addEventListener("click", () => {
      toolMetric = btn.getAttribute("data-tool-metric");
      document.querySelectorAll("[data-tool-metric]").forEach(b => b.setAttribute("aria-pressed", String(b === btn)));
      renderTools();
    });
  });
  renderTools();

  // 9. 分歧题诊断浏览器（modern-web-guidance: accordion）
  const disAll = [];
  for (const [arm, info] of Object.entries(DATA.disagreements || {})) {
    for (const r of (info.rows || [])) disAll.push({ ...r, arm });
  }
  const disArmSel = document.getElementById("dis-arm");
  const disDimSel = document.getElementById("dis-dim");
  const disDirSel = document.getElementById("dis-dir");
  const disSearch = document.getElementById("dis-q");
  const disList = document.getElementById("disagree-list");
  const disCount = document.getElementById("dis-count");
  const toggleBtn = document.getElementById("toggle-all-btn");

  const disArms = Array.from(new Set(disAll.map(r => r.arm))).sort();
  const disDims = Array.from(new Set(disAll.map(r => r.dimension))).sort();
  disArmSel.appendChild(el("option", { value: "all", text: `全部对照臂 (${disArms.length})` }));
  disArms.forEach(a => disArmSel.appendChild(el("option", { value: a, text: `${a} vs ${BASE}` })));
  disDimSel.appendChild(el("option", { value: "all", text: "全部维度" }));
  disDims.forEach(d => disDimSel.appendChild(el("option", { value: d, text: d })));

  function syncToggleAllBtn() {
    const items = disList.querySelectorAll(":scope > details");
    const allOpen = items.length > 0 && Array.prototype.every.call(items, d => d.open);
    toggleBtn.setAttribute("aria-expanded", String(allOpen));
  }

  function renderDisagreements() {
    const fa = disArmSel.value, fd = disDimSel.value, fdir = disDirSel.value;
    const q = (disSearch.value || "").trim().toLowerCase();
    const filtered = disAll.filter(r => {
      if (fa !== "all" && r.arm !== fa) return false;
      if (fd !== "all" && r.dimension !== fd) return false;
      if (fdir === "loss" && !(r.delta_pp < 0)) return false;
      if (fdir === "win" && !(r.delta_pp > 0)) return false;
      if (q) {
        const hay = `${r.task_id} ${r.cluster} ${r.dimension} ${r.why || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    disCount.textContent = `显示 ${filtered.length} / ${disAll.length} 题`;
    disList.replaceChildren();
    if (!filtered.length) {
      disList.appendChild(el("div", { class: "empty", text: disAll.length ? "没有匹配当前筛选条件的分歧题。" : "所有配对题在各臂间结果完全一致。" }));
      syncToggleAllBtn();
      return;
    }
    for (const r of filtered) {
      const cls = r.delta_pp > 0 ? "ok" : "bad";
      const brDisp = r.base_rate_display ?? `${Math.round(r.base_rate * 100)}%`;
      const arDisp = r.arm_rate_display ?? `${Math.round(r.arm_rate * 100)}%`;
      const dDisp = r.delta_display ?? fmtSigned(r.delta_pp, 0);
      const sum = el("summary", null,
        el("span", { class: "mono", style: { fontWeight: 600 }, text: r.task_id }),
        el("span", { class: "badge neutral", text: `${r.arm} vs ${BASE}` }),
        el("span", { class: "badge neutral", text: r.dimension }),
        el("span", { class: "pill", text: `簇 ${r.cluster}` }),
        el("span", { class: `badge ${cls}`, text: `${brDisp} → ${arDisp} (${dDisp}分)` })
      );
      const grid = el("div", { class: "dis-grid" },
        el("div", { class: "dis-kv" }, el("div", { class: "k", text: "正确率 (对/总)" }), el("div", { class: "v", text: `${BASE}: ${r.base_ok}/${r.base_n} · ${r.arm}: ${r.arm_ok}/${r.arm_n}` })),
        el("div", { class: "dis-kv" }, el("div", { class: "k", text: "平均 API 轮次" }), el("div", { class: "v", text: `${BASE}: ${r.base_turns_display ?? fmt(r.base_turns, 1)} · ${r.arm}: ${r.arm_turns_display ?? fmt(r.arm_turns, 1)}` })),
        el("div", { class: "dis-kv" }, el("div", { class: "k", text: "峰值上下文 (tok)" }), el("div", { class: "v", text: `${BASE}: ${r.base_peak_k_1f_display ?? fmt(r.base_peak / 1e3, 1)}k · ${r.arm}: ${r.arm_peak_k_1f_display ?? fmt(r.arm_peak / 1e3, 1)}k` })),
        el("div", { class: "dis-kv" }, el("div", { class: "k", text: "裁切 / 返工 / 压缩" }), el("div", { class: "v", text: `${BASE}: ${r.base_pruned}/${r.base_reread}/${r.base_comp} · ${r.arm}: ${r.arm_pruned}/${r.arm_reread}/${r.arm_comp}` }))
      );
      const detailText = r.fail_detail ? JSON.stringify({ status: r.fail_status, detail: r.fail_detail }, null, 2) : (r.why || "（无额外失败详情）");
      const body = el("div", { class: "dis-body" }, grid, el("pre", { class: "code-box", text: detailText }));
      disList.appendChild(el("details", null, sum, body));
    }
    syncToggleAllBtn();
  }

  function toggleAllDisagreements() {
    const expand = toggleBtn.getAttribute("aria-expanded") !== "true";
    for (const d of disList.querySelectorAll(":scope > details")) d.open = expand;
    syncToggleAllBtn();
  }
  document.addEventListener("command", e => {
    if (e.command !== "--toggle-all") return;
    toggleAllDisagreements();
  }, { capture: true });
  if (!Object.hasOwn(HTMLButtonElement.prototype, "commandForElement")) {
    toggleBtn.addEventListener("click", toggleAllDisagreements);
  }
  document.addEventListener("toggle", e => {
    if (e.target && e.target.matches && e.target.matches("#disagree-list > details")) syncToggleAllBtn();
  }, { capture: true });

  [disArmSel, disDimSel, disDirSel].forEach(s => s.addEventListener("change", renderDisagreements));
  disSearch.addEventListener("input", renderDisagreements);
  renderDisagreements();

  document.getElementById("footer").textContent =
    `DSH-Bench ${META.bench_version || ""} · 单文件离线交互式报告（零外部依赖，所有数据已安全转义）`;
})();
</script>
</body>
</html>
"""


def render_html(report_data, scorecard_data=None, title="DSH-Bench 交互式评测报告"):
    """将 analyze.py 的结构化数据与可选 scorecard 数据渲染为单文件 HTML 字符串。

    占位符只在原始模板上扫描一次（按分片拼接），替换产物不再参与后续替换（审计 S-F2）：
    title 或载荷里出现字面量 ``__DATA_JSON__`` / ``__TITLE__`` 时原样保留，不会互相注入。"""
    payload = {"report": report_data, "scorecard": normalize_scorecard(scorecard_data)}
    values = {
        "__TITLE__": html.escape(str(title), quote=True),
        "__DATA_JSON__": _safe_json_script(payload),
    }
    # re.split 带捕获组：偶数下标是模板原文，奇数下标是恰好出现一次的占位符。
    parts = _PLACEHOLDER_RE.split(HTML_TEMPLATE)
    tokens = parts[1::2]
    if tokens.count("__TITLE__") != 1 or tokens.count("__DATA_JSON__") != 1:
        raise ValueError("HTML 模板必须各含恰好一个 __TITLE__ 与 __DATA_JSON__ 占位符")
    return "".join(part if i % 2 == 0 else values[part] for i, part in enumerate(parts))


_PLACEHOLDER_RE = re.compile(r"(__TITLE__|__DATA_JSON__)")


def main():
    ap = argparse.ArgumentParser(description="生成单文件零依赖交互式 HTML 报告")
    ap.add_argument("--data", required=True, help="analyze.py --json-out 导出的 JSON 文件")
    ap.add_argument("--scorecard", default=None, help="可选 scorecard.json 文件路径")
    ap.add_argument("--out", default="report.html", help="输出 HTML 文件路径")
    ap.add_argument("--title", default=None, help="自定义页面标题")
    a = ap.parse_args()

    report_data = json.load(open(a.data, encoding="utf-8"))
    sc_data = json.load(open(a.scorecard, encoding="utf-8")) if (a.scorecard and os.path.isfile(a.scorecard)) else None
    meta = report_data.get("meta") or {}
    title = a.title or f"DSH-Bench 交互式报告 ({meta.get('model') or 'benchmark'})"
    doc = render_html(report_data, sc_data, title=title)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    open(a.out, "w", encoding="utf-8").write(doc)
    print(f"已生成交互式 HTML 报告：{a.out}（{len(doc.encode('utf-8')) / 1024:.1f} KB，零外部依赖）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
