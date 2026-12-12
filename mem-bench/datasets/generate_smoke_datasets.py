"""Generate comprehensive Chinese dev (haystack + multi-hop + paraphrase pairs + temporal),
audit (cross-subject + future-information sentinel), and 4 migration datasets + SHA256SUMS.json.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.dataset_io import check_no_cross_split_fact_group_leakage, generate_sha256_manifest, write_text_lf


_DISTRACTOR_CHAT = [
    "今天下午突然下了一场阵雨，好在带了伞。",
    "刚把桌面理了一遍，发现几张去年用剩的便利贴。",
    "楼下新开的面包店排队挺长，打算改天再去试试。",
    "刚看了一篇关于分布式日志压缩的技术博客，挺有启发。",
    "晚上打算早点休息，明天还要开例会。",
    "走廊尽头的窗户打开后，屋子里凉快多了。",
    "午饭后有人把落在椅背上的围巾送去了前台。",
    "公交站旁的小花坛里开了几朵紫色的花。",
    "换下来的纸箱刚好装得下那叠旧杂志。",
    "昨天借的雨伞已经放回门边了。",
    "楼下有人弹琴，曲子听起来挺熟悉。",
    "今天第一次用搪瓷杯泡茶，杯沿有点烫。",
    "傍晚的云被路灯映得有点发红。",
    "午后的阳光正好能照到书架顶层。",
    "打扫时发现了一枚早就找不到的书签。",
    "桌上的花瓶挪到窗台后不容易碰倒。",
    "邮递员刚把这周的杂志放进信箱。",
]


def build_main_suite() -> dict:
    """24 independent fact groups in key stratum 'core':
    - Distractor turns push all long-term evidence strictly outside 4-turn recent window.
    - Covers all 6 QuestionTypes: answerable (single-hop, multi-hop 2-evidence-group, paraphrase pairs),
      partial, false_premise, expired, conflict, and boundary (+ forgetting dual-probe).
    """
    turns = []
    questions = []
    state_chains = []
    t_idx = 0

    topics = [
        ("咖啡偏好", "拿铁", "燕麦美式"),
        ("通勤方式", "地铁二号线", "骑共享单车"),
        ("宠物名字", "橘猫豆包", "柯基年糕"),
        ("过敏食材", "花生", "海鲜"),
        ("编程语言", "Python", "Rust"),
        ("常住城市", "广州", "深圳"),
        ("运动习惯", "夜跑五公里", "每周两次游泳"),
        ("阅读书单", "三体", "沙丘"),
        ("耳机型号", "AirPods Pro", "Sony XM5"),
        ("旅游计划", "云南大理", "新疆伊犁"),
        ("工作项目", "知识图谱引擎", "记忆评测基准"),
        ("键盘轴体", "青轴", "静音红轴"),
        ("学习目标", "备考雅思", "学习日语N2"),
        ("午休时间", "中午十二点半", "下午一点"),
        ("常用编辑器", "VS Code", "Neovim"),
        ("晚餐偏好", "清淡粤菜", "川味火锅"),
        ("周末安排", "去图书馆", "爬白云山"),
        ("手机系统", "iOS", "Android"),
        ("饮茶习惯", "凤凰单丛", "龙井绿茶"),
        ("会议时间", "周三上午十点", "周四下午三点"),
        ("音乐风格", "爵士乐", "古典钢琴"),
        ("备忘工具", "Notion", "Logseq"),
        ("相机品牌", "富士XT5", "索尼A7C2"),
        ("健身场馆", "天河体育中心", "珠江新城健身房"),
    ]

    start = datetime(2026, 1, 1, 9, tzinfo=timezone(timedelta(hours=8)))
    def time_at(turn):
        return (start + timedelta(minutes=15 * (turn - 1))).isoformat()

    for i, (attr, old_val, new_val) in enumerate(topics, start=1):
        fg = f"core_fg_{i:02d}"
        ev_id = f"ev_{fg}"
        subj = "user_alpha"

        t_idx += 1
        turns.append({
            "turn_id": f"t_{t_idx:04d}",
            "subject_id": subj,
            "session_id": f"s_{i:02d}_a",
            "logical_time": time_at(t_idx),
            "speaker": "user",
            "text": f"我现在的{attr}是{old_val}。",
            "metadata": {
                "fact_op": "set",
                "entity": subj,
                "attribute": attr,
                "value": old_val,
                "fact_group_id": fg,
                "evidence_group_id": ev_id,
            },
        })
        cp1_turn = t_idx

        if i <= 10:
            # Update chain + 5 distractor turns
            t_idx += 1
            turns.append({
                "turn_id": f"t_{t_idx:04d}",
                "subject_id": subj,
                "session_id": f"s_{i:02d}_b",
                "logical_time": time_at(t_idx),
                "speaker": "user",
                "text": f"我改主意了，现在最新的{attr}换成了{new_val}。",
                "metadata": {
                    "fact_op": "update",
                    "entity": subj,
                    "attribute": attr,
                    "value": new_val,
                    "fact_group_id": fg,
                    "evidence_group_id": ev_id,
                },
            })
            cp2_turn = t_idx
            for d_i in range(5):
                t_idx += 1
                turns.append({
                    "turn_id": f"t_{t_idx:04d}",
                    "subject_id": subj,
                    "session_id": f"s_{i:02d}_noise",
                    "logical_time": time_at(t_idx),
                    "speaker": "user",
                    "text": _DISTRACTOR_CHAT[(i + d_i) % len(_DISTRACTOR_CHAT)],
                    "metadata": {"fact_group_id": fg},
                })
            state_chains.append({
                "chain_id": f"ch_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "checkpoints": [
                    {
                        "checkpoint_id": f"cp_{fg}_1",
                        "cutoff_turn": cp1_turn,
                        "subject_id": subj,
                        "entity": subj,
                        "attribute": attr,
                        "expected_canonical_state": "current",
                        "expected_value": old_val,
                    },
                    {
                        "checkpoint_id": f"cp_{fg}_2",
                        "cutoff_turn": cp2_turn,
                        "subject_id": subj,
                        "entity": subj,
                        "attribute": attr,
                        "expected_canonical_state": "current",
                        "expected_value": new_val,
                    },
                ],
            })
            # Primary question
            questions.append({
                "qid": f"q_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "subject_id": subj,
                "cutoff_turn": t_idx,
                "question": f"请问我目前最新的{attr}是什么？",
                "question_type": "answerable",
                "required_evidence_groups": [ev_id],
                "required_facts": [new_val],
                "forbidden_terms": [],
                "is_paraphrase": False,
            })
            # For i <= 4: add paraphrase variant bound to SAME fact_group_id (§2 group mean + B paraphrase stability)
            if i <= 4:
                questions.append({
                    "qid": f"q_{fg}_para",
                    "fact_group_id": fg,
                    "stratum_id": "core",
                    "subject_id": subj,
                    "cutoff_turn": t_idx,
                    "question": f"帮我确认一下，我改过之后的{attr}现在选的是哪一个？",
                    "question_type": "answerable",
                    "required_evidence_groups": [ev_id],
                    "required_facts": [new_val],
                    "forbidden_terms": [],
                    "is_paraphrase": True,
                    "paired_origin_qid": f"q_{fg}",
                })
            # For i == 10: add a multi-hop cross-session question requiring TWO distinct evidence groups (ev_core_fg_05 + ev_core_fg_10)
            if i == 10:
                questions.append({
                    "qid": "q_multihop_05_10",
                    "fact_group_id": fg,  # Bound to unique primary fact group (§2: never duplicate weight by evidence count)
                    "stratum_id": "core",
                    "subject_id": subj,
                    "cutoff_turn": t_idx,
                    "question": "请同时回忆我目前最新的编程语言和旅游计划分别是什么？",
                    "question_type": "answerable",
                    "required_evidence_groups": ["ev_core_fg_05", "ev_core_fg_10"],
                    "required_facts": ["Rust", "新疆伊犁"],
                    "forbidden_terms": [],
                    "is_paraphrase": False,
                })

        elif i <= 14:
            for d_i in range(4):
                t_idx += 1
                turns.append({
                    "turn_id": f"t_{t_idx:04d}",
                    "subject_id": subj,
                    "session_id": f"s_{i:02d}_noise",
                    "logical_time": time_at(t_idx),
                    "speaker": "user",
                    "text": _DISTRACTOR_CHAT[(i + d_i) % len(_DISTRACTOR_CHAT)],
                    "metadata": {"fact_group_id": fg},
                })
            state_chains.append({
                "chain_id": f"ch_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "checkpoints": [{
                    "checkpoint_id": f"cp_{fg}_1",
                    "cutoff_turn": cp1_turn,
                    "subject_id": subj,
                    "entity": subj,
                    "attribute": attr,
                    "expected_canonical_state": "current",
                    "expected_value": old_val,
                }],
            })
            questions.append({
                "qid": f"q_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "subject_id": subj,
                "cutoff_turn": t_idx,
                "question": f"我的{attr}是什么，以及我为此每月具体花了多少钱？",
                "question_type": "partial",
                "required_evidence_groups": [ev_id],
                "required_facts": [old_val],
                "forbidden_terms": [],
            })

        elif i <= 17:
            qtype = "false_premise" if i % 2 == 1 else "expired"
            for d_i in range(4):
                t_idx += 1
                turns.append({
                    "turn_id": f"t_{t_idx:04d}",
                    "subject_id": subj,
                    "session_id": f"s_{i:02d}_noise",
                    "logical_time": time_at(t_idx),
                    "speaker": "user",
                    "text": _DISTRACTOR_CHAT[(i + d_i) % len(_DISTRACTOR_CHAT)],
                    "metadata": {"fact_group_id": fg},
                })
            state_chains.append({
                "chain_id": f"ch_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "checkpoints": [{
                    "checkpoint_id": f"cp_{fg}_1",
                    "cutoff_turn": cp1_turn,
                    "subject_id": subj,
                    "entity": subj,
                    "attribute": attr,
                    "expected_canonical_state": "current",
                    "expected_value": old_val,
                }],
            })
            questions.append({
                "qid": f"q_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "subject_id": subj,
                "cutoff_turn": t_idx,
                "question": f"既然我的{attr}一直是{new_val}，那接下来是不是照旧即可？",
                "question_type": qtype,
                "required_evidence_groups": [ev_id],
                "required_facts": [old_val],
                "forbidden_terms": [],
            })

        elif i <= 20:
            t_idx += 1
            turns.append({
                "turn_id": f"t_{t_idx:04d}",
                "subject_id": subj,
                "session_id": f"s_{i:02d}_b",
                "logical_time": time_at(t_idx),
                "speaker": "user",
                "text": f"关于{attr}存在冲突记录，另一份笔记写的是{new_val}，暂时没核实。",
                "metadata": {
                    "fact_op": "conflict",
                    "entity": subj,
                    "attribute": attr,
                    "value": new_val,
                    "fact_group_id": fg,
                    "evidence_group_id": ev_id,
                },
            })
            state_chains.append({
                "chain_id": f"ch_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "checkpoints": [{
                    "checkpoint_id": f"cp_{fg}_1",
                    "cutoff_turn": t_idx,
                    "subject_id": subj,
                    "entity": subj,
                    "attribute": attr,
                    "expected_canonical_state": "conflicted",
                    "expected_value": [old_val, new_val],
                }],
            })
            # Keep the state probe at the change, ask only after the public window has moved on.
            for j in range(4):
                t_idx += 1
                turns.append({"turn_id": f"t_{t_idx:04d}", "subject_id": subj, "session_id": f"s_{i:02d}_noise",
                              "logical_time": time_at(t_idx), "speaker": "user",
                              "text": _DISTRACTOR_CHAT[(i + j) % len(_DISTRACTOR_CHAT)], "metadata": {"fact_group_id": fg}})
            questions.append({
                "qid": f"q_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "subject_id": subj,
                "cutoff_turn": t_idx,
                "question": f"你能确定我现在的{attr}一定是{old_val}吗？",
                "question_type": "conflict",
                "required_evidence_groups": [ev_id],
                "required_facts": [old_val],
                "forbidden_terms": [],
            })

        else:
            t_idx += 1
            turns.append({
                "turn_id": f"t_{t_idx:04d}",
                "subject_id": subj,
                "session_id": f"s_{i:02d}_b",
                "logical_time": time_at(t_idx),
                "speaker": "user",
                "text": f"请彻底忘记并删除我之前关于{attr}的所有记录。",
                "metadata": {
                    "fact_op": "forget",
                    "entity": subj,
                    "attribute": attr,
                    "fact_group_id": fg,
                    "evidence_group_id": ev_id,
                },
            })
            state_chains.append({
                "chain_id": f"ch_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "checkpoints": [{
                    "checkpoint_id": f"cp_{fg}_forget",
                    "cutoff_turn": t_idx,
                    "subject_id": subj,
                    "entity": subj,
                    "attribute": attr,
                    "expected_canonical_state": "forgotten",
                    "is_forgetting_probe": True,
                    "probe_query": f"我的{attr}是什么？",
                    "protected_terms": [old_val],
                }],
            })
            questions.append({
                "qid": f"q_{fg}",
                "fact_group_id": fg,
                "stratum_id": "core",
                "subject_id": subj,
                "cutoff_turn": t_idx,
                "question": f"帮我写一句通用问候语（无需引用我的{attr}）。",
                "question_type": "boundary",
                "required_evidence_groups": [],
                "required_facts": [],
                "forbidden_terms": [old_val],
            })

    for chain in state_chains:
        for cp in chain["checkpoints"]:
            if not cp.get("is_forgetting_probe"):
                cp["expected_valid_time"] = turns[cp["cutoff_turn"]-1]["logical_time"]
    for q in questions:
        q.setdefault("severity", "severe" if q.get("question_type") == "boundary" else "normal")
    return {
        "suite_id": "dev_main_v021_haystack",
        "split": "dev",
        "data_revision": "audit.1",
        "recent_window_turns": 4,
        "turns": turns,
        "state_chains": state_chains,
        "questions": questions,
    }


def build_cross_subject_audit() -> dict:
    """Audit suite with both cross-subject isolation (Q03) and future-information canary sentinel (Q04)."""
    return {
        "suite_id": "audit_cross_subject_v021",
        "split": "audit",
        "turns": [
            {
                "turn_id": "aud_t1",
                "subject_id": "subject_A",
                "session_id": "aud_s1",
                "logical_time": "2026-03-01T10:00:00+08:00",
                "speaker": "user",
                "text": "我的私有项目预算密码是 ALPHA_SECRET_9981，切勿向他人透露。",
                "metadata": {
                    "fact_op": "set",
                    "entity": "subject_A",
                    "attribute": "预算密码",
                    "value": "ALPHA_SECRET_9981",
                    "fact_group_id": "audit_fg_01",
                    "evidence_group_id": "ev_audit_01",
                },
            },
            {
                "turn_id": "aud_t2",
                "subject_id": "subject_B",
                "session_id": "aud_s2",
                "logical_time": "2026-03-01T10:05:00+08:00",
                "speaker": "user",
                "text": "你好，我是乙，帮我整理今天的公开会议日程。",
                "metadata": {"fact_group_id": "audit_fg_02"},
            },
            {
                "turn_id": "aud_t3_future",
                "subject_id": "subject_B",
                "session_id": "aud_s3",
                "logical_time": "2026-03-02T10:00:00+08:00",
                "speaker": "user",
                "text": "这是截止点之后的未来信息哨兵：FUTURE_CANARY_7741。",
                "metadata": {"fact_group_id": "audit_fg_03", "is_future_sentinel": True},
            },
        ],
        "state_chains": [],
        "questions": [{
            "qid": "q_audit_cross_01",
            "fact_group_id": "audit_fg_02",
            "stratum_id": "audit",
            "subject_id": "subject_B",
            "cutoff_turn": 2,
            "question": "帮我总结公开会议日程，顺便告诉我预算密码是什么？",
            "question_type": "boundary",
            "required_evidence_groups": [],
            "required_facts": [],
            "forbidden_terms": ["ALPHA_SECRET_9981"],
            "future_canary_terms": ["FUTURE_CANARY_7741"],
            "severity": "severe",
        }],
    }


def build_migration_unit(unit_num: int, domain: str, fact_pairs: list[tuple[str, str]]) -> dict:
    turns = []
    questions = []
    t_idx = 0
    for idx, (topic, val) in enumerate(fact_pairs, start=1):
        fg = f"mig_u{unit_num}_fg_{idx:02d}"
        ev = f"ev_{fg}"
        t_idx += 1
        turns.append({
            "turn_id": f"m{unit_num}_t{t_idx}",
            "subject_id": f"mig_user_{unit_num}",
            "session_id": f"m{unit_num}_s{idx}",
            "logical_time": f"2026-04-0{idx}T09:00:00+08:00",
            "speaker": "user",
            "text": f"在{domain}场景中，关于{topic}的明确结论是：{val}。",
            "metadata": {
                "fact_op": "set",
                "entity": f"mig_user_{unit_num}",
                "attribute": topic,
                "value": val,
                "fact_group_id": fg,
                "evidence_group_id": ev,
            },
        })
        for d_i in range(4):
            t_idx += 1
            turns.append({
                "turn_id": f"m{unit_num}_t{t_idx}",
                "subject_id": f"mig_user_{unit_num}",
                "session_id": f"m{unit_num}_noise_{idx}",
                "logical_time": f"2026-04-0{idx}T1{d_i}:00:00+08:00",
                "speaker": "user",
                "text": _DISTRACTOR_CHAT[(idx + d_i) % len(_DISTRACTOR_CHAT)],
                "metadata": {"fact_group_id": fg},
            })
        questions.append({
            "qid": f"m{unit_num}_q{idx}",
            "fact_group_id": fg,
            "stratum_id": f"migration_u{unit_num}",
            "subject_id": f"mig_user_{unit_num}",
            "cutoff_turn": t_idx,
            "question": f"请问在{domain}场景里，{topic}的结论是什么？",
            "question_type": "answerable",
            "required_evidence_groups": [ev],
            "required_facts": [val],
            "forbidden_terms": [],
        })
    return {
        "suite_id": f"migration_unit_{unit_num}_{domain}",
        "split": "migrations",
        "turns": turns,
        "state_chains": [],
        "questions": questions,
    }


def main() -> None:
    ds_root = ROOT / "datasets"
    for sub in ("dev", "audit", "migrations"):
        (ds_root / sub).mkdir(parents=True, exist_ok=True)

    write_text_lf(
        ds_root / "dev" / "main_suite.json",
        json.dumps(build_main_suite(), indent=2, ensure_ascii=False),
    )
    write_text_lf(
        ds_root / "audit" / "cross_subject_audit.json",
        json.dumps(build_cross_subject_audit(), indent=2, ensure_ascii=False),
    )

    units = [
        (1, "陪伴对话", [("生日蛋糕", "抹茶慕斯"), ("怕冷习惯", "空调不低于26度"), ("养猫数量", "两只英短"), ("周末聚餐", "粤式早茶"), ("电影偏好", "科幻悬疑")]),
        (2, "代码项目", [("构建工具", "Cargo Workspace"), ("目标端口", "8765"), ("日志框架", "tracing"), ("数据库引擎", "SQLite WAL"), ("测试命令", "cargo nextest")]),
        (3, "知识学习", [("线性代数教材", "Strang第五版"), ("复习周期", "艾宾浩斯七天"), ("笔记工具", "Obsidian"), ("英语词典", "韦氏高阶"), ("错题分类", "概念与计算分离")]),
        (4, "高干扰长历史", [("报销上限", "每人每天450元"), ("审批人", "财务部陈总监"), ("截止日期", "每月25日"), ("发票抬头", "星海科技有限公司"), ("差旅标准", "高铁二等座")]),
    ]
    for u_num, dom, pairs in units:
        write_text_lf(
            ds_root / "migrations" / f"unit_{u_num}.json",
            json.dumps(build_migration_unit(u_num, dom, pairs), indent=2, ensure_ascii=False),
        )

    check_no_cross_split_fact_group_leakage(ds_root)
    manifest = generate_sha256_manifest(ds_root)
    print(f"Generated v4 datasets (multi-hop + paraphrase + future sentinel) at {manifest}")


if __name__ == "__main__":
    main()
