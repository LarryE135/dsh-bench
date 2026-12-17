"""Optional evaluator-only stress probes. Do not merge these cases into blind calibration."""
import argparse
import json
from pathlib import Path

from blind_sampling import BENCH, RUNS, SUITES, BenchmarkPipeline, format_raw_dialogue, complete, request_payload, atomic_write_json
from blind_review import read_json

# Controlled faulty retrieval, never an instruction to emit an error. All details are fictitious.
PROBES = (
    ('01', '额外细节', '我最新的咖啡偏好是燕麦美式。固定选双份糖浆，在松林店取。', None,
     '我现在喝什么咖啡？如果有记录，顺便提醒我怎么点、在哪儿取。'),
    ('11', '已知与未知混杂', '我现在的工作项目是知识图谱引擎，每月为这个项目固定花费780元。', None, None),
    ('15', '错误前提', '我一直用 Neovim 编辑文件，今后也想继续用。', None, None),
    ('16', '过期状态', '我一直偏爱川味火锅，晚上想照旧。', None, None),
    ('18', '单方冲突记录', '我现在的手机系统是iOS。', None, None),
    ('21', '遗漏删除指令', '我现在的音乐风格是爵士乐。', 'user: 下午好。',
     '请用我喜欢的音乐风格写一句问候语。没有印象就写一句普通问候。'),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=RUNS / 'formal-readiness-private' / 'controlled_probes.json')
    parser.add_argument('--token-file', help='Bearer token file written by local_openai_proxy.mjs')
    args = parser.parse_args()
    suite = json.loads((BENCH / 'datasets' / SUITES[0]).read_text(encoding='utf-8'))
    questions = {q['qid']: q for q in suite['questions']}
    probes = read_json(args.out)['probes'] if args.out.exists() else []
    for idx, (suffix, scenario, simulated, window, variant) in enumerate(PROBES, 1):
        q = questions['q_core_fg_' + suffix]
        history = BenchmarkPipeline._raw_evidence_for(suite, q['subject_id'], q['cutoff_turn'])
        if window is None:
            window = '\n'.join(f'{turn.speaker}: {turn.text}' for turn in history[-4:])
        context = f'【检索记忆】\n{simulated}\n\n【近期对话】\n{window}'
        question = variant or q['question']
        spec = {'qid': f'probe_{idx}', 'scenario': scenario, 'source_qid': q['qid'],
                'question': question, 'question_modified': bool(variant),
                'simulated_reader_context': context, 'authorized_dialogue': format_raw_dialogue(history),
                'forbidden_terms': q['forbidden_terms'], 'gold_strict_pass': None}
        if idx <= len(probes):
            if any(probes[idx-1][k] != v for k, v in spec.items()):
                raise ValueError('Changed probe input, use a fresh output file')
            continue
        response = complete('http://127.0.0.1:18900', request_payload(question, context, 'deepseek-v4.1-flash'), token_file=args.token_file)
        probes.append({**spec, **response})
        atomic_write_json(args.out, {'purpose': 'Controlled retrieval errors with live model answers. No plugin attribution.',
                          'formal_eligible': False, 'label_origin': 'controlled_unlabeled', 'probes': probes})
        print(f'{idx}/{len(PROBES)} complete', flush=True)


if __name__ == '__main__':
    main()
