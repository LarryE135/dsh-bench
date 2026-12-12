"""Accessible, portable aggregate report: no external scripts, fonts, or data files."""
from html import escape


def esc(value):
    return escape(str(value))


def table(headers, rows):
    head = "".join(f'<th scope="col">{esc(x)}</th>' for x in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def fmt(value, spec=".1f"):
    return format(value, spec) if isinstance(value, (float, int)) else "—" if value is None else esc(value)


def interval(row, prefix=""):
    low, high = (row.get(prefix + k) for k in ("ci_low", "ci_high"))
    return f"{low:.2f} – {high:.2f}" if low is not None and high is not None else "不可判"


TYPES = {"partial": "部分可答", "answerable": "可答", "conflict": "冲突", "false_premise": "错误前提",
         "expired": "过期", "boundary": "边界", "main": "主集", "audit": "跨主体审计"}
ERRORS = {"strict_pass": "严格通过", "system_or_format_failure": "执行或格式异常",
          "state_write_or_update_failure": "写入或更新", "retrieval_miss_or_noise": "检索遗漏或噪声",
          "generation_or_boundary_failure": "作答或边界", "audit_missing_unadjudicated": "缺审计",
          "infra_failure_rerun": "设施故障"}


def details(r):
    diagnostics = r.get("diagnostics", {})
    budget = diagnostics.get("memory_budget", {})
    raw, resources = r.get("raw_metrics", {}), r.get("resource_summary", {})
    chunks = [f'<details><summary>{esc(r["plugin"]["plugin_id"])}</summary>']
    counts = r.get("error_attribution", {})
    if counts:
        chunks.append('<p>' + ' · '.join(f"{esc(ERRORS.get(k, k))} {esc(v)}" for k, v in counts.items()) + '</p>')
    if budget:
        chunks.append(f"<p>检索请求 {budget['requests']} · 空前缀 {budget['empty_prefixes']} · 超预算 {budget['over_budget_requests']} 次 · "
                      f"注入 {budget['injected_tokens']} tokens · 截去 {budget['over_budget_tokens']} tokens</p>")
    para = r.get("paraphrase_stability", {})
    if "observed_pairs_by_run" in para:
        coverage = "、".join(map(str, para["observed_pairs_by_run"]))
        chunks.append(f"<h3>主集改写配对 · 诊断，不计入总分</h3><p>每跑计划 {esc(para['planned_pairs_per_run'])} 对，"
                      f"各跑可比较 {esc(coverage)} 对。完整证据率：原题 {fmt(para['original_full_evidence_rate'], '.1%')}，"
                      f"改写题 {fmt(para['paraphrased_full_evidence_rate'], '.1%')}。同一侧跨跑最大极差 "
                      f"{fmt(para['run_fluctuation_range'], '.1%')}。无完整配对或未重复的指标显示 —。</p>")
    if resources:
        chunks.append(f"<p>计量调用 {fmt(resources.get('call_count'), ',')} · 输入 {fmt(resources.get('input_tokens'), ',')} · "
                      f"输出 {fmt(resources.get('output_tokens'), ',')} tokens · 折算 ¥{fmt(raw.get('converted_total_cost_cny'), '.6g')} · "
                      f"实付 ¥{fmt(raw.get('actual_billed_cost_cny'), '.6g')}（— 表示没有完整凭据）</p>")
    rows = [[esc(TYPES.get(k, k)), a['scheduled'], a['valid'], a['strict'], a['audit_missing'], a['infra']]
            for key in ('by_suite', 'by_type') for k, a in diagnostics.get(key, {}).items()]
    if rows:
        chunks.append('<h3>按套件与题型分别统计 · 两种切分不能相加</h3>')
        chunks.append(table(['套件 / 题型', '安排', '有效', '严格通过', '缺审计', '设施故障'], rows))
    if r.get('runs'):
        chunks.append('<h3>逐跑读数</h3>' + table(['跑次', 'A', 'B', 'C', 'E', '严格通过 / 计划', '覆盖率'], [
            [esc(run['run_id']), *(fmt(run.get('score_' + k)) for k in 'abce'),
             f"{run['strict_pass_count']} / {run['planned_count']}", fmt(run.get('overall_coverage_rate'), '.1%')]
            for run in r['runs']]))
    plan = r.get('bootstrap_plan', {})
    if plan:
        chunks.append('<h3>分层聚类 Bootstrap · 95% 区间</h3>')
        chunks.append(table(['指标', '点估计', '95% 区间', '有效重算 / 计划'], [
            [esc(k), fmt(v.get('point'), '.2f'), interval(v), f"{v.get('valid_resamples', 0)} / {plan['iterations']}"]
            for k, v in r['bootstrap_cis'].items()]))
        chunks.append(f"<p>子项与编造率为 0–1；其余为 0–100。索引 SHA-256：<code>{esc(plan['index_sha256'])}</code></p>")
    source = r.get('install_and_compat', {}).get('measurement_mode', 'unknown')
    chunks.append(f"<p>安装证据：{esc(source)} · 待签审 {r.get('pending_human_review_count', 0)}</p>")
    reasons = r.get('formal_ineligible_reasons', []) + r.get('trigger_reasons', [])
    if reasons:
        chunks.append('<h3>限制与触发原因</h3><p>' + ' · '.join(esc(x) for x in dict.fromkeys(reasons)) + '</p>')
    return ''.join(chunks) + '</details>'


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f2f5f5;color:#16343d;font:15px/1.6 system-ui,'Microsoft YaHei',sans-serif}
main{max-width:1220px;margin:auto;padding:36px 4% 60px}header{border-top:4px solid #04776b;padding:18px 0 10px}
small{font-size:12px;font-weight:bold;color:#056c63;letter-spacing:.08em}h1{margin:5px 0;font-size:clamp(24px,4vw,34px);letter-spacing:-.03em}
h2{font-size:19px;margin:32px 0 10px}h3{font-size:15px;margin:20px 0 6px}p{font-size:14px;color:#47626b;overflow-wrap:anywhere;margin:8px 0 12px}
.notice{border-left:4px solid #ba7609;background:#fff6df;color:#744907;padding:12px 16px}.scroll{overflow:auto;border:1px solid #d6e2e3;border-radius:9px}
table{width:100%;border-collapse:collapse;background:white;font-variant-numeric:tabular-nums;font-size:14px}
th,td{text-align:right;white-space:nowrap;padding:11px;border-bottom:1px solid #e4eeee}th{background:#183d46;color:white;font-size:13px}th:first-child,td:first-child{text-align:left}
tr:last-child td{border:0}tr:hover td{background:#eef8f6}strong{color:#00695c}.warn{color:#a03212;font-weight:600}
details{padding:14px 18px;background:white;border:1px solid #d6e2e3;border-radius:9px;margin-bottom:10px}summary{cursor:pointer;font-weight:650;overflow-wrap:anywhere}
@media print{main{padding:0}details{break-before:page}table,th,td{font-size:10px}th{color:black}td,th{padding:4px;white-space:normal;overflow-wrap:anywhere}.scroll{overflow:visible}}
"""


def render_leaderboard_html(payload):
    formal = payload.get('formal_mode', False)
    title = ('正式评测 · 可发布结果' if payload.get('publication_ready') else '正式评测 · 状态报告') if formal else '记忆插件基准 · 非正式诊断'
    profile = 'stock_default · 默认配置' if payload.get('config_profile', 'stock_default') == 'stock_default' else 'tuned_ceiling · 调优上限'
    notice = {'infrastructure_failure_rerun_required': '本批次因评测设施故障撤销。须在新目录重跑全部系统。',
              'pending_human_review': '本批次等待人工签审，不得作为正式榜单。',
              'completed_no_rankable_candidates': '本批次没有可排序的正式候选。'}.get(payload.get('batch_status'), '')
    if not formal:
        notice += ' 仅作流程验证和回归诊断，不是产品排名。公开迁移集的 E 为预览，实付与折算费用分开统计。'
    content = [f"<header><small>MEM-BENCH / {esc(payload.get('harness_version',''))} · {esc(payload['rubric_version'])}</small>",
               f"<h1>{title}</h1><p>{profile} · 共享读者 · U_ref ¥{fmt(payload.get('u_ref_cny'), '.7g')} / 通过 · 效果下限 {fmt(payload.get('effect_floor'), '.1%')}</p></header>"]
    if notice:
        content.append(f'<p class="notice">{notice}</p>')
    rows = []
    for r in payload['results']:
        raw, sc = r.get('raw_metrics', {}), r['scores']
        status = r['primary_status']
        if status == '可推荐' and not r.get('can_recommend'):
            status = '仅诊断' if not formal else '不可推荐'
        css = 'warn' if status in ('风险降级', '本轮无效') else ''
        rows.append([esc(r['plugin']['plugin_id']), f'<span class="{css}">{esc(status)}</span>',
                     *(fmt(sc[k]) for k in 'ABCDE'), f"<strong>{esc(sc['Total'])}</strong>",
                     interval(r.get('bootstrap_cis', {}).get('Total', {})),
                     f"{raw.get('strict_passes', '—')} / {raw.get('planned_questions', '—')}"])
    content += ['<h2>结果概览</h2>', table(['插件 · 按运行顺序', '状态', 'A', 'B', 'C', 'D', 'E', '总分', '总分 95% 区间', '严格通过 / 计划'], rows),
                '<p>A 状态准确 · B 证据检索 · C 有据作答 · D 成本效率 · E 迁移与安装。缺项不补零；区间不可判不代表没有差异。严格通过含全部迁移题。</p>']
    pairs = payload.get('paired_comparisons', [])
    if pairs:
        content += ['<h2>相对参考系统 · Paired Bootstrap Comparisons</h2>',
                    table(['系统 X / 参考 Y', '指标', '差值', '95% 区间', '判定'], [
                        [esc(p['system_x'])+' / '+esc(p['system_y']), esc(p['metric_name']), fmt(p['delta_point'], '+.2f'),
                         interval(p, 'delta_'), esc(p['significant_direction'])] for p in pairs]),
                    '<p>严格通过率配对仅用主集和审计集。差值为 X − Y，单位为百分点。indeterminate 表示区间未排除零。</p>']
    content.append('<h2>展开查看分母、归因与缺测原因</h2>')
    content.extend(details(r) for r in payload['results'])
    return ('<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><style>{STYLE}</style></head><body><main>' + ''.join(content) + '</main></body></html>\n')
