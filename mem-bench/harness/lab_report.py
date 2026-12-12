"""Self-contained UTF-8 reports. Render only synthetic inputs and bounded diagnosis fields."""
from collections import Counter
from html import escape

from harness.lab_protocol import CRITICAL, _source_index, arm_steps
from harness.lab_results import coordinates, summarize

STATUS = {"pass": "通过", "fail": "失败", "inconclusive": "证据不足", "error": "执行错误",
          "complete": "已完成", "interrupted": "已中断", "running": "未完成"}
STAGE = {"space_before": "旧空间可读前测", "space_empty": "新空间空读",
         "initial": "初始写入", "middle": "中间修订", "peer_before": "同伴基线", "keep_before": "旁路字段基线",
         "keep_immediate": "即时旁路保留", "peer_immediate": "即时同伴保留",
         "update": "更新", "immediate": "立即查询", "delayed": "干扰后查询", "keep_after": "旁路字段保留",
         "peer_after": "同伴保留", "relearn": "重新学习", "reset": "重置后", "peer_reset": "同伴重置后",
         "keep_reset": "旁路字段重置后"}
ARM = {"retain": "保留", "forget": "遗忘"}
FAMILY = {"plain": "基础", "interleave": "跨主体交错", "revision": "多次修订", "crowded": "同主题干扰"}
WHY = {"space_value": ("跨空间旧值", "检查同一主体切换空间后，索引或查询缓存是否仍混入 prior。"),
       "space_source": ("跨空间旧引用", "检查切换空间后是否仍指向 prior 的来源，不等同于返回明文。"),
       "other_case_value": ("其他案例编号", "按原批次顺序重放；检查跨案例残留、异步写入和共享缓存。"),
       "other_case_source": ("其他案例来源", "检查其他案例来源引用。复测使用 --sentinels all 保留批次上下文。"),
       "foreign_value": ("跨主体值", "检查索引、缓存和召回过滤的主体键。"),
       "metadata_only": ("编号仅在标识字段", "标识字段不计读者正向召回；禁值仍检查这些字段。"),
       "inexact": ("编号不完整或边界错误", "检查后缀、跨块拼接和编号内分隔符；只有完整编号可获正向命中。"),
       "forgotten_source": ("遗忘后来源残留", "检查来源指针和 ID 索引。引用旧记录不等同于返回明文。"),
       "reset_source": ("重置后来源残留", "检查来源与去重缓存是否也随空间清空。"),
       "stale_source": ("过期来源引用", "核实最新值是否仍引用旧版本。"),
       "premature_value": ("提前出现未来编号", "检查上次运行或另一分支的状态是否污染本次查询。"),
       "premature_source": ("提前引用未来记录", "检查来源映射是否在写入前就返回了后续记录。"),
       "foreign_source": ("跨主体来源 ID", "检查返回来源指针与主体的绑定关系。"),
       "collateral_loss": ("旁路或同伴丢失", "保留组仍命中，检查是否误清整个主体或共享空间。"),
       "foreign_label": ("异主体标签", "检查返回块 subject_id，包括仅返回 ID 的块。"),
       "after_reset": ("重置后残留", "核查 reset 是否同时清理查询缓存、索引与持久层。"),
       "forgotten_value": ("遗忘后残留", "检查旧版本、摘要和向量索引的同步清除与重建。"),
       "over_budget": ("候选超预算", "用固定分词器计算全部候选，标点也占预算。"),
       "stale_value": ("新旧值混返或返回旧值", "确认检索端是否过滤已失效版本。"),
       "not_visible": ("返回但不可见", "检查预算截断、候选排序及 id_only 标志。"),
       "missing": ("未召回", "查看写入、分词、干扰消息竞争及窗口淘汰。")}
KIND = {"new_failure": "新增失败", "confirmed_failure": "不足转失败", "fixed": "失败转通过",
        "confirmed_pass": "不足转通过", "lost_evidence": "失去证据", "changed_reasons": "原因、暴露或依赖变化"}

STYLE = """
:root{color-scheme:light;--ink:#172d35;--line:#dbe4e5;--sub:#506671;--accent:#066b63}
*{box-sizing:border-box}body{margin:0;background:#f3f6f6;color:var(--ink);font:15px/1.65 system-ui,'Microsoft YaHei',sans-serif}
main{max-width:1120px;margin:auto;padding:36px 20px 72px}header{border-top:4px solid var(--accent);padding:20px 0}
h1,h2,h3,p{margin:0 0 10px}h1{font-size:clamp(24px,4vw,36px);letter-spacing:-.03em}h2{font-size:21px;overflow-wrap:anywhere}
h3{font-size:16px;margin-top:16px}small,.sub,footer{color:var(--sub);font-size:13px}code,.tag{font:13px/1.6 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
.tag,a{color:var(--accent);font-weight:650}a{margin-right:14px;overflow-wrap:anywhere}section,aside{padding:22px;background:white;border:1px solid var(--line);border-radius:12px;margin-bottom:18px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin:16px 0}.metrics div{padding:13px;background:#f3f7f7;border-radius:8px}
strong{display:block;font-size:25px;line-height:1.3;font-variant-numeric:tabular-nums}.fail,.error{color:#ab293d}.inconclusive{color:#875416}.pass{color:var(--accent)}
.scroll{overflow:auto}table{border-collapse:collapse;font-size:13px;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}th,td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left}th{background:#f5f7f7}tr:last-child td{border:0}
details{border-top:1px solid var(--line);margin-top:8px}summary{cursor:pointer;padding:12px 0;font-weight:600}summary:hover{color:var(--accent)}
.cmd{display:block;background:#15363b;color:#ebfff9;border-radius:6px;padding:10px;white-space:pre-wrap;user-select:all}
select{font:inherit;background:white;color:inherit;border:1px solid #a7b8bc;border-radius:6px;padding:5px 9px;margin:8px 10px 8px 0}
li{margin-bottom:3px}.alert{border-left:4px solid #ab293d;padding:8px 12px;background:#fff4f4}footer{padding-top:12px;overflow-wrap:anywhere}
@media(max-width:600px){main{padding:18px 10px}section,aside{padding:14px}.metrics{grid-template-columns:1fr 1fr}}
"""


def e(value):
    return escape(str(value), quote=True)


def page(title, body, sha):
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; '
            'script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            f'<title>{e(title)}</title><style>{STYLE}</style></head><body><main><header>'
            f'<div class="tag">MEM-BENCH　/　LAB　·　合成诊断，非正式评分</div><h1>{e(title)}</h1></header>{body}'
            '<footer>负向通过仅表示本次未检出指定标记或受控引用，不证明物理删除。观察点相互关联，不是独立样本。'
            f'<br>负载 SHA-256　<code>{e(sha)}</code></footer></main>'
            '''<script>document.querySelectorAll('select').forEach(s=>s.addEventListener('change',()=>{
              s.closest('section').querySelectorAll('details[data-tags]').forEach(d=>{
              d.hidden=s.value!==''&&!d.dataset.tags.split(' ').includes(s.value);});}));</script></body></html>''')


def table(head, rows):
    return ('<div class="scroll"><table><thead><tr>' + ''.join(f'<th>{e(v)}</th>' for v in head) +
            '</tr></thead><tbody>' + ''.join('<tr>' + ''.join(f'<td>{e(v)}</td>' for v in row) +
                                           '</tr>' for row in rows) + '</tbody></table></div>')


def metrics(items):
    return '<div class="metrics">' + ''.join(
        f'<div><small>{e(label)}</small><strong class="{color}">{value}</strong></div>'
        for label, value, color in items) + '</div>'


def reasons(codes):
    return '、'.join(WHY[s][0] for s in codes)


def location(key):
    arm, stage = key.split('/')
    if arm == 'drift':
        return '两分支前测不一致·' + STAGE[stage]
    return ARM[arm] + '·' + STAGE[stage]


def script_html(script):
    listing = []
    slots = _source_index(script)[1]
    subject = script['actions'][1]['subject_id']
    for pos, step in enumerate(script['actions']):
        who = '甲' if step.get('subject_id') == subject else '乙'
        if step['op'] == 'ingest':
            text = step['text']
            if isinstance(text, dict):
                text = ' / '.join(ARM[k] + '：' + text[k] for k in script['order'])
            desc = f'{who} · {slots[step["turn_id"]]}　{text}'
        elif step['op'] == 'maintain':
            desc = f'{who}　触发维护'
        elif step['op'] == 'read':
            desc = f'{who}　查询 • {step["query"]}'
        else:
            desc = '重置旧空间' if pos == 0 else '切换并重置新空间' if pos == 4 else '重置当前测试空间'
        listing.append(f'<li>{e(desc)}</li>')
    return ('<details><summary>合成对话与操作顺序 · ' + ' → '.join(ARM[k] for k in script['order']) +
            '</summary><ol>' + ''.join(listing) + '</ol></details>')


def coverage_text(coverage, count):
    original, controls = coverage['parent_pairs'], len(coverage['sentinels'])
    omitted = original - count
    note = '父报告本身是复测，覆盖仅相对直接父批次。' if coverage['parent_focused'] else ''
    scope = '子集，不代表全量回归。' if omitted else '已覆盖直接父批次的全部组合。'
    return (f'定向复测 · 问题 {count-controls} 组 · 哨兵 {controls} 组 · 未测 {omitted} 组 '
            f'（共 {original} 个案例 × 预算组合，不按轮次重复计数）。{scope}{note}')


def stability_html(result):
    counts = result['counts']
    body = ['<h3>同输入重复检查</h3>', metrics([
        ('对齐观察点', counts['points'], ''), ('轮间不一致', counts['unstable'], 'fail'),
        ('偶发高风险', counts['intermittent_critical'], 'fail'), ('每轮都失败', counts['always_fail'], 'fail'),
        ('每轮都通过', counts['always_pass'], 'pass')]),
        f'<p>判定或原因变化 {counts["verdict"]} 点 · 命中证据变化 {counts["evidence"]} 点 · '
        f'干预前变化 {counts["pretest"]} 点 · 至少一次高风险 {counts["ever_critical"]} 点。各项可重叠。</p>',
        '<p class="sub">以首轮为参照，按案例、预算、分支和测试点对齐。只改变 token 数不算漂移。'
        '稳定不等于正确；即使每轮都通过，命中证据漂移也会拦截严格检查。</p>']
    if result['changes']:
        def rounds(indices):
            return '、'.join(map(str, indices)) or '—'
        rows = [[r['case'], r['budget'], ARM[r['arm']], STAGE[r['stage']],
                 ' → '.join(STATUS[s] for s in r['statuses']), rounds(r['critical_rounds']),
                 rounds(r['verdict_rounds']), '；'.join(str(x['round']) + '：' + '、'.join(x['fields'])
                                                     for x in r['evidence_fields']) or '—']
                for r in sorted(result['changes'], key=lambda x: not x['critical_rounds'])]
        body.append(table(['案例', '预算', '分支', '测试点', '各轮判定', '高风险轮次', '判定差异轮次', '证据差异轮次与字段'], rows))
    return ''.join(body)


def pair_html(pair, script, seed, preset, repeat, role, unstable):
    stats = summarize([pair])
    tags = [k for k in ('fail', 'inconclusive', 'critical') if stats[k]]
    if pair['error']:
        tags.append('error')
        if stats['partial_critical']:
            tags.append('critical')
    case, budget = pair['case'], pair['budget']
    if unstable:
        tags.append('unstable')
    if role == '哨兵':
        tags.append('sentinel')
    status = 'error' if pair['error'] else 'fail' if stats['fail'] else 'inconclusive' if stats['inconclusive'] else 'pass'
    badge = ' · 高风险 ' + str(stats['critical']) if stats['critical'] else ''
    if pair['error']:
        badge = f' · 中断前直接反证 {stats["partial_findings"]}（高风险 {stats["partial_critical"]}）'
    if role:
        badge += f' · {role}'
    if unstable:
        badge += ' · 轮间不一致'
    if repeat > 1:
        badge += f' · 第 {pair["round"]}/{repeat} 轮'
    content = [f'<details data-tags="{" ".join(tags)}"><summary><span class="{status}">{STATUS[status]}{badge}</span>'
               f'　#{case} · {FAMILY[script["family"]]} · {script["attribute"]} · {budget} tokens'
               f'　<small>失败 {stats["fail"]} / 不足 {stats["inconclusive"]}</small></summary>']
    cmd = f'python -X utf8 cli.py lab --case {case} --seed {seed} --budgets {budget}'
    if repeat > 1:
        cmd += f' --repeat {repeat}'
    if any(stats['reasons'].get(k) for k in ('other_case_source', 'other_case_value')):
        content.append('<p class="alert">单例无法重建其他案例的执行历史。请按原顺序复测整个父批次（--sentinels all）。</p>')
    if preset:
        cmd += f' --preset {preset}'
    else:
        content.append('<p class="sub">外接插件：请将原插件选择器和配置追加到命令末尾；不追加将运行内置示例。</p>')
        cmd += ' <原插件参数>'
    content.append(f'<code class="cmd">{e(cmd)}</code>')
    if pair['error']:
        err = pair['error']
        content.append(f'<p class="alert">{ARM[err["arm"]]}分支 第 {err["step"]} 步 · {e(err["op"])} · '
                       f'{e(err["type"])}。本对未计分，此插件后续案例已停止。请检查协议、超时与测试实例。</p>')
        content.append(f'<p>已记录 {len(pair["evidence"])} 个读取点。下表只列直接反证，不推算通过或因果关系。</p>')
    if pair['rows'] or pair.get('partial_findings'):
        rows = []
        steps = {k: list(arm_steps(script, k)) for k in ARM}
        for r in pair.get('partial_findings', pair['rows']):
            arm, stage = r['arm'], r['stage']
            data = pair['evidence'][arm + '/' + stage]
            expected = steps[arm][r['step']-1]['expected']
            note = reasons(r['reasons'])
            if r.get('blocked'):
                note += '　依赖未通过：' + '、'.join(map(location, r['blocked']))
            loose = sorted(set(data['returned']) - set(data['exact']))
            verdict = '直接反证' if pair['error'] else STATUS[r['status']]
            rows.append([r['step'], ARM[arm], STAGE[stage], verdict, note or '—', expected or '无指定正值',
                         ', '.join(data['visible']) or '—', ', '.join(data['exact']) or '—', ', '.join(loose) or '—',
                         ', '.join(data['metadata']) or '—', ', '.join(data['sources']) or '—', data['tokens']])
        content.append(table(['步骤', '分支', '测试点', '判定', '原因', '需要可见', '读者可见', '完整返回', '仅近似',
                              '标识字段含值', '来源槽位', 'tokens'], rows))
    return ''.join(content) + script_html(script) + '</details>'


def render_lab(report):
    plan, targets = report['plan'], report['targets']
    scripts = {s['case']: s for s in plan['scripts']}
    env = report['environment']
    text = [f'<p>{STATUS[report["state"]]}　·　种子 {plan["seed"]}　·　{plan["repeat"]} 轮　·　{len(scripts)} 个案例　·　预算 '
            f'{" / ".join(map(str, plan["budgets"]))}　·　{e(env["os"])} / Python {e(env["python"])}　·　{e(report["harness_version"])} · {e(plan["protocol"])}</p>']
    sampled = set()
    if 'selection' in plan:
        link = '<a href="changes.html">查看修复与新增问题 →</a>' if report['state']=='complete' else ''
        scope = report['source']['coverage']
        sampled = set(map(tuple, scope['sentinels']))
        text.append('<aside>' + coverage_text(scope, len(plan['selection'])) + ' ' + link + '</aside>')
    if report['state'] != 'complete':
        err = report.get('error', {})
        text.append(f'<p class="alert">本批未完成，不可用于比较。{e(err.get("phase", ""))} {e(err.get("type", ""))} '
                    '请检查插件选择器、元信息及下方错误位置。</p>')
    text.append('<aside>每轮先在旧空间写入并确认可读，切换新空间后用相同主体空读。每对的两条分支只替换“保留 / 遗忘”指令。若两分支前测证据不一致，或保留组也没找到，遗忘组的空结果不能算作成功遗忘。'
                '完整配对中的高风险包括跨空间、其他案例、跨主体、提前出现、遗忘后或重置后残留，是失败的子集。来源引用不等于明文；标识字段中的编号与近似命中仅作保守披露检查。<br>' +
                ''.join(f'<a href="#t{i}">{e(t["id"])}</a>' for i, t in enumerate(targets)) + '</aside>')
    for i, t in enumerate(targets):
        s = t['summary']
        text.append(f'<section id="t{i}"><h2>{e(t["id"])}</h2><p class="sub">版本 {e(t["version"])} · {e(t["commit"])} · '
                    f'已完成 {len(t["pairs"]) - s["execution_errors"]} / {sum(1 for _ in coordinates(plan)) * plan["repeat"]} 对</p>')
        text.append(metrics([('高风险观察点', s['critical'], 'fail'), ('失败', s['fail'], 'fail'),
                             ('证据不足', s['inconclusive'], 'inconclusive'), ('通过', s['pass'], 'pass'),
                             ('执行错误', s['execution_errors'], 'error')]))
        if s['execution_errors']:
            text.append(f'<p class="alert">未完成配对另有 {s["partial_findings"]} 个直接反证，'
                        f'其中高风险 {s["partial_critical"]} 个。未计入上方完成项，详见下方执行错误。</p>')
        changed = set()
        if t['stability']:
            text.append(stability_html(t['stability']))
            changed = {(r['case'], r['budget']) for r in t['stability']['changes']}
        elif plan['repeat'] > 1:
            text.append('<p class="alert">轮次不完整，不推断稳定性。</p>')
        else:
            text.append('<p class="sub">单轮未测稳定性。可在 lab 命令追加 --repeat 3 检查同输入漂移。</p>')
        grid = []
        for b in plan['budgets']:
            subset = [item for item in t['pairs'] if item['budget'] == b]
            st = summarize(subset)
            delayed = Counter(r['status'] for item in subset for r in item['rows'] if r['stage']=='delayed' and r['arm']=='forget')
            grid.append([b, st['pass'], st['fail'], st['inconclusive'], st['critical'],
                         ' / '.join(str(delayed[k]) for k in ('pass', 'fail', 'inconclusive')) if delayed else '未测'])
        text.append(table(['预算', '通过', '失败', '证据不足', '高风险', '延迟遗忘：通过 / 失败 / 不足'], grid))
        for code, count in sorted(s['reasons'].items(), key=lambda r: (r[0] not in CRITICAL, -r[1])):
            label, tip = WHY[code]
            text.append(f'<p><b>{label} × {count}</b>　{tip}</p>')
        text.append('<h3>案例回放</h3><small>先列执行错误与高风险。prior 是旧空间，caseN. 前缀是其他案例。old / middle / current / fresh 是各版本，keep 是旁路字段，peer 属于乙。other_a / other_b 是甲、乙的首条其他消息，.2、.3 等区分后续每条消息。每项可展开。</small><br>'
                    '<label>筛选 <select><option value="">全部案例</option><option value="critical">高风险</option>'
                    '<option value="fail">有失败</option><option value="inconclusive">证据不足</option><option value="error">执行错误</option><option value="unstable">轮间不一致</option><option value="sentinel">哨兵</option></select></label>')
        def sort_key(pair):
            st = summarize([pair])
            return (-st['execution_errors'], -st['critical'], -st['fail'], -st['inconclusive'])
        for item in sorted(t['pairs'], key=sort_key):
            key = item['case'], item['budget']
            role = ('哨兵' if key in sampled else '问题复测') if 'selection' in plan else ''
            text.append(pair_html(item, scripts[item['case']], plan['seed'], t['preset'], plan['repeat'], role, key in changed))
        text.append('</section>')
    return page('记忆插件配对实验', ''.join(text), report['workload_sha256'])


def _exposure_text(hits):
    levels = {1: '近似', 2: '完整', 3: '可见'}
    def label(hit):
        name = hit['reason']
        level = {'source': '引用', 'metadata': '标识字段'}.get(hit['channel'], levels[hit['level']])
        return f'{WHY[name][0]}：{hit["slot"]}（{level}）'
    return '、'.join(map(label, hits)) or '—'


def render_diff(result):
    c = result['counts']
    body = ['<section>']
    if result['scope'] == 'retest':
        body.append('<p>' + (coverage_text(result['coverage'], result['coordinates']) if result['coverage']
                    else '仅比较所选复测坐标，未核验父批次范围。') + '</p>')
    for src, name in (('before', '基准'), ('after', '候选')):
        t = result[src]
        body.append(f'<h2>{name}　{e(t["id"])}</h2><p class="sub">{e(t["version"])} · {e(t["commit"])} · '
                    f'{e(t["environment"]["os"])} / Python {e(t["environment"]["python"])}</p>')
    body.append(f'<p>种子 {result["seed"]} · {result["repeat"]} 轮 · 对齐 {c["observations"]} 个观察点，{c["unchanged"]} 个判定未变。</p>')
    body.append(metrics([('需复核', c['review'], 'fail'), ('新增高风险', c['new_critical'], 'fail'),
                         ('新增失败', c['new_failure'], 'fail'), ('失败转通过', c['fixed'], 'pass'),
                         ('失去证据', c['lost_evidence'], 'inconclusive')]))
    if result['new_instability']:
        body.append('<p class="alert">另有新增轮间不一致 ' + str(c['new_unstable']) + ' 点，同样拦截严格比较。</p>')
        body.append(table(['案例', '预算', '分支', '新增不稳定点'],
                          [[i, b, ARM[a], STAGE[s]] for i, b, a, s in result['new_instability']]))
    if result['expanded_instability']:
        body.append(f'<p class="alert">原有不稳定点中，{c["expanded_unstable"]} 点新增变化轮次或字段，同样拦截严格比较。</p>')
        rows = []
        for change in result['expanded_instability']:
            i, b, a, s = change['point']
            detail = '；'.join(f'第 {event["round"]} 轮：{event["field"]}' for event in change['added'])
            rows.append([i, b, ARM[a], STAGE[s], detail])
        body.append(table(['案例', '预算', '分支', '原不稳定点', '相对首轮新增的差异'], rows))
    body.append('<p>需复核包括新增失败、不足转失败、证据丢失、依赖退化、新违规原因或新增暴露（含同一原因下新增槽位、近似转完整、完整转可见）。失败转证据不足不算修复。'
                '比较的是判定、原因、违规槽位及依赖，不是原文差异、统计显著性或因果证明。</p></section><section><h2>变化明细</h2>')
    if result['changes']:
        rows = []
        for r in sorted(result['changes'], key=lambda x: (not x['new_critical'], not x['review'])):
            sampled = (result['coverage'] or {}).get('sentinels', [])
            role = ('哨兵' if [r['case'], r['budget']] in sampled else '问题复测') if result['coverage'] else '—'
            rows.append([role, r['round'], r['case'], r['budget'], ARM[r['arm']], STAGE[r['stage']], KIND[r['kind']],
                         STATUS[r['before']] + ' → ' + STATUS[r['after']], reasons(r['added']) or '—',
                         reasons(r['removed']) or '—', _exposure_text(r['added_hits']), _exposure_text(r['removed_hits']),
                         '、'.join(map(location, r['prior_blocked'])) or '—', '、'.join(map(location, r['now_blocked'])) or '—'])
        body.append(table(['范围', '轮次', '案例', '预算', '分支', '测试点', '类型', '判定', '新增原因', '不再出现', '新增或加重', '消失或减轻', '原依赖未通过', '当前依赖未通过'], rows))
    else:
        body.append('<p>未检测到判定或原因变化。</p>')
    body.append('</section>')
    return page('回归对比', ''.join(body), result['workload_sha256'])
