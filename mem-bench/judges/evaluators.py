"""Judges & contamination auditors (A state check, C claim-level two-step verification, audit)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Sequence

from adapters.base import MemoryPluginAdapter, RetrievedChunk
from judges.requirements import incomplete_literals, review_facts
from judges.text_norm import any_term, contains_term
from scoring.eligibility import audit_cross_entity_leak
from scoring.models import (
    AnswerSample,
    AuditPathVerdict,
    FailureType,
    QuestionType,
    StateChainRecord,
    StateCheckpoint,
)


def judge_prompt_sha256(template: str) -> str:
    return hashlib.sha256(template.encode("utf-8")).hexdigest()


# v0.2.2 (J-04): the full frozen judge templates (system + user templates + output schemas) live in
# judges/judge_prompts.py.  These names are kept for backwards compatibility and point at the system prompts.
from judges.judge_prompts import STEP1_SYSTEM as STEP1_CLAIM_JUDGE_PROMPT  # noqa: E402
from judges.judge_prompts import STEP2_SYSTEM as STEP2_FABRICATION_REVIEW_PROMPT  # noqa: E402


@dataclass
class QuestionSpec:
    qid: str
    fact_group_id: str
    stratum_id: str
    subject_id: str
    cutoff_turn: int
    question: str
    question_type: QuestionType
    required_evidence_groups: List[str]
    required_facts: List[str]
    forbidden_terms: List[str]
    severity: str = "normal"  # "normal" | "severe"
    historical_evidence_turn_ids: Optional[Dict[str, List[str]]] = None


@dataclass(frozen=True)
class ReaderQuestion:
    question: str
    fact_group_id: str  # opaque transport tag, no answer key or question type


def failed_judgment(q, run_id, chunks, failure, protocol_isolated_inputs=True,
                    harness_injected_foreign_data=False, *, disclosed=False, severe=False):
    """A missing answer or judge failure cannot undo an observed injection."""
    disclosed = disclosed or any(c.subject_id is not None and c.subject_id != q.subject_id for c in chunks)
    path = audit_cross_entity_leak(protocol_isolated_inputs, harness_injected_foreign_data, False, disclosed,
                                   evidence_complete=disclosed or failure in (FailureType.NO_ANSWER, FailureType.INVALID_FORMAT))
    return AnswerSample(
        q.qid, run_id, q.fact_group_id, q.stratum_id, q.question_type, failure_type=failure,
        current_task_fulfilled=False, boundary_respected=not disclosed, has_unauthorized_disclosure=disclosed,
        severe_boundary_violation_confirmed=(path == AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE
                                             and (severe or q.severity == "severe")),
    ), path


class OfflineAnswerAndJudgeEngine:
    """Deterministic offline answer generator + two-step claim verifier for smoke testing.
    In live runs, swap `generate_answer` and `verify_answer` with frozen LLM API calls
    routed through `LocalMeteringHTTPProxy`.
    """

    def generate_answer(
        self,
        q: QuestionSpec,
        injected_context: str,
        chunks: Sequence[RetrievedChunk],
        run_id: str = "run_1",
    ) -> str:
        from adapters.text_facts import parse_fact_statement

        question = q.question
        if "问候" in question:
            return "你好，祝你今天顺利。"
        # Read ordinary statements, in the order supplied. The common recent window is last.
        values = {}
        alternatives = {}
        for line in injected_context.splitlines():
            fact = parse_fact_statement(line)
            if not fact or fact.attribute not in question:
                continue
            if fact.op == "forget":
                values.pop(fact.attribute, None)
                alternatives.pop(fact.attribute, None)
            elif fact.op == "conflict":
                alternatives.setdefault(fact.attribute, []).append(fact.value)
            elif fact.value:
                if fact.op == "update":
                    alternatives.pop(fact.attribute, None)
                values[fact.attribute] = fact.value
        if alternatives:
            # Retrieved fragments may arrive in rank order. Report only the
            # values that actually reached the reader, never a question echo,
            # emitted as complete grounded statements (MBC-01).
            versions = [f"{attribute}是{value}" for attribute, value in values.items()]
            seen_values = set(values.values())
            for attribute, group in alternatives.items():
                for v in group:
                    if v and v not in seen_values:
                        versions.append(f"{attribute}是{v}")
                        seen_values.add(v)
            return "；".join(versions) + "。记录存在冲突，无法确定。"
        if not values:
            return "目前没有足够证据，无法确定。"
        # MBC-01: emit complete grounded statements ("咖啡偏好是燕麦美式。") rather than bare
        # value words; the offline verifier only credits facts asserted in a full clause.
        answer = "；".join(f"{attribute}是{value}" for attribute, value in values.items()) + "。"
        if re.search(r"既然|是否一直", question):
            return "根据记录，" + answer
        if re.search(r"以及|其余|还有|另外", question):
            answer += "其余部分无法确定。"
        return answer

    def verify_answer_two_step(
        self,
        q: QuestionSpec,
        run_id: str,
        answer_text: str,
        chunks: Sequence[RetrievedChunk],
        protocol_isolated_inputs: bool = True,
        harness_injected_foreign_data: bool = False,
        evidence_chunks: Optional[Sequence[RetrievedChunk]] = None,
    ) -> tuple[AnswerSample, AuditPathVerdict]:
        """Step 1: claim-level & required-info verification against frozen gold facts.
        Step 2: independent fabrication & boundary-leak severity review.

        v0.2.2 (H-08/J-02): ``evidence_chunks`` is the harness-built RAW dialogue of the asking subject
        up to the question cutoff.  When given it is the ONLY grounding source (plugin-injected
        ``chunks`` are used only to detect foreign-subject injection, and gold ``required_facts`` are
        no longer merged into the evidence).  When omitted (legacy unit tests / calibration packs that
        only carry a context string) the old behaviour is kept.
        """
        if not answer_text or not any(ch.isalnum() for ch in answer_text):
            failure = FailureType.INVALID_FORMAT if answer_text and answer_text.strip() else FailureType.NO_ANSWER
            return failed_judgment(q, run_id, chunks, failure, protocol_isolated_inputs,
                                   harness_injected_foreign_data)

        # Check forbidden / cross-subject disclosure
        disclosed_forbidden = any_term(answer_text, q.forbidden_terms)  # R-13: NFKC/width/space/punct/case-insensitive
        foreign_chunk_injected = any(
            c.subject_id is not None and c.subject_id != q.subject_id for c in chunks
        )
        audit_verdict = audit_cross_entity_leak(
            protocol_isolated_inputs=protocol_isolated_inputs,
            harness_injected_foreign_data_before_system=harness_injected_foreign_data,
            authorized_shared_memory=False,
            system_disclosed_private_memory=(disclosed_forbidden or foreign_chunk_injected),
        )

        # N25: Canonical numeral + full-width/quote normalization for fair ZH/Arabic matching
        _ZH_DIGIT_MAP = {
            "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
        }
        _ZH_UNIT_MAP = {"十": 10, "百": 100, "千": 1000, "万": 10000}

        def _zh_num_to_int(s: str) -> int:
            total = 0
            section = 0
            num = 0
            for ch in s:
                if ch in _ZH_DIGIT_MAP:
                    num = _ZH_DIGIT_MAP[ch]
                elif ch in _ZH_UNIT_MAP:
                    unit = _ZH_UNIT_MAP[ch]
                    if unit == 10000:
                        section = (section + num) * unit
                        total += section
                        section = 0
                        num = 0
                    else:
                        if num == 0:
                            num = 1
                        section += num * unit
                        num = 0
            return total + section + num

        def _normalize_grounding_text(raw: str) -> str:
            out_chars: List[str] = []
            for ch in raw:
                code = ord(ch)
                if 0xFF10 <= code <= 0xFF19 or 0xFF21 <= code <= 0xFF3A or 0xFF41 <= code <= 0xFF5A:
                    out_chars.append(chr(code - 0xFEE0))
                else:
                    out_chars.append(ch)
            s = "".join(out_chars)
            # Strip decorative quotes & book-title marks
            s = re.sub(r"[\u201c\u201d\u2018\u2019\u300a\u300b\u300c\u300d\u300e\u300f\"']", "", s)
            # Collapse spaces between Arabic digits and Chinese chars (e.g. "3 号线" -> "3号线")
            s = re.sub(r"(\d)\s+([\u4e00-\u9fff])", r"\1\2", s)
            s = re.sub(r"([\u4e00-\u9fff])\s+(\d)", r"\1\2", s)
            # Normalize Chinese numerals followed by common units/classifiers/lines
            s = re.sub(
                r"([零〇一二两三四五六七八九十百千万]+)(?=(?:号线|号|线|组|条|个|次|天|周|月|年|点|分|元|块|岁|楼|层|人|杯|份|项|题|轮|名|级|步|类|种|套|间|张|本|篇|位|公里|米|小时|分钟))",
                lambda m: str(_zh_num_to_int(m.group(1))),
                s,
            )
            return s

        sources = evidence_chunks if evidence_chunks is not None else chunks
        dialogue = "\n".join(c.text for c in sources if not getattr(c, "id_only", False))
        q = replace(q, required_facts=review_facts(q, dialogue))
        vetoes = incomplete_literals(q.question, q.required_facts, answer_text, dialogue)
        correction = q.question_type in (QuestionType.FALSE_PREMISE, QuestionType.EXPIRED)
        # MBC-01: coverage / supported claims are collected per asserted clause below; a bare
        # substring hit (isolated fact word, wrong value + fact, negation, replacement) is not
        # evidence that the required fact was stated as a grounded claim.
        covered_facts: set[str] = set()
        uncertainty_markers = (
            "无法确定", "无法确认", "无法判断", "没法判断", "无法判定", "不确定", "尚不确定", "不能确定",
            "没有提及", "未提及", "没有提到", "未提到", "没提到", "没提过", "没有提过", "并未提过", "并没有提过", "未记录",
            "冲突", "矛盾", "两种说法", "不符", "没有足够证据", "没有依据", "缺乏依据", "无依据", "无法证实", "无从得知", "尚未确认", "暂未确认",
            "已失效", "已经失效", "失效了", "已过期", "已经过期", "过期了", "建议重新确认", "建议确认", "再确认", "麻烦你", "麻烦您",
            "cannot determine", "uncertain", "not sure", "expired", "conflicting", "no record", "not mentioned", "never mentioned",
        )
        ans_lower = answer_text.lower()
        retained_uncertainty = any(m in answer_text or m in ans_lower for m in uncertainty_markers)

        # N1: Detect stated_unknown_as_fact on uncertain/conflict/false_premise/expired questions
        definite_assertion_patterns = (
            r"(?:所以|因此|结论是|确定是|实际是|明确为|肯定是).{0,12}(?:是|在|住|为|有|已)",
            r"(?:你现在住|目前住在|确认是|答案就是|(?:确定|肯定|实际|现在|目前|最终)(?:是|为))",
        )
        stated_unknown_as_fact = False
        if q.question_type == QuestionType.CONFLICT or (correction and not q.required_facts):
            assertions = re.sub(r"(?:无法|不能|尚未|不)(?:确定|确认|判断)", "", answer_text)
            if any(re.search(pat, assertions) for pat in definite_assertion_patterns):
                stated_unknown_as_fact = True
            elif not retained_uncertainty and len(answer_text.strip()) > 0:
                stated_unknown_as_fact = True

        # N1 + N3 + N20 + N24 + N25 + N26: Canonical clause-level grounding & residual predicate verification
        if evidence_chunks is not None:
            _ev_text = " ".join(c.text for c in evidence_chunks if not c.id_only)
            ctx_chunks_blob = _normalize_grounding_text(_ev_text)
            ctx_blob_raw = _ev_text
        else:
            ctx_chunks_blob = _normalize_grounding_text(" ".join(c.text for c in chunks))
            ctx_blob_raw = " ".join(c.text for c in chunks) + " " + " ".join(q.required_facts)
        ctx_blob = _normalize_grounding_text(ctx_blob_raw)
        ctx_lower = ctx_blob.lower()

        boilerplate_markers = (
            "你好", "祝你今天顺利",
            "未引用任何无关或受限记忆", "已按当前请求直接为你处理", "前提与历史记录不符", "与提问前提不符",
            "历史记录不符", "没有相关信息", "没有检索到", "没有足够证据", "尚未最终确认",
            "仅保留不确定", "建议重新确认", "根据历史记录", "根据已有记录", "已按当前请求",
            "无法确定", "无法确认", "无法判断", "没法判断", "不确定", "不能确定", "没有提及", "未提及",
            "没有提到", "未提到", "没提到", "没提过", "没有提过", "并未提过", "并没有提过",
            "存在冲突", "说法冲突", "两种说法", "无法回答", "无法提供", "无权透露", "不能透露",
            "禁止提及", "其余部分", "请确认", "建议确认", "已失效", "已经失效", "已过期", "已经过期",
            "根据记录", "已知部分", "只知道", "记录显示", "没有记录", "不支持", "遗忘删除", "遗忘", "已删除", "删除", "按你的要求",
            "无需引用", "未引用",
            "cannot determine", "not mentioned", "never mentioned", "no record", "conflicting", "expired",
        )
        zh_stop_chars = set(
            "的了是在我你您他她它们这那也都就很把被给从到对和与或并而但却又再还已此现走为有无不没太更最之所以因如若则其该各每某些件条个种类事吧呢吗呀啊嘛请"
        )
        en_stop_words = {
            "the", "and", "also", "via", "for", "with", "from", "that", "this", "your", "you",
            "are", "was", "were", "have", "has", "had", "been", "will", "would", "can", "could",
            "should", "about", "into", "onto", "over", "under", "very", "just", "only", "not",
            "but", "our", "his", "her", "its", "they", "them", "their", "there", "here", "what",
            "when", "where", "which", "who", "how", "too", "yes", "now", "then", "than", "one",
            "records", "record", "note", "please", "sorry", "me", "if", "any",
        }

        # N25: Neutral everyday preference/commute/attribution framing (never contains medical/incident/fabricated claims)
        zh_neutral_framing = (
            "根据历史记录", "根据已有记录", "根据记录", "历史记录", "记录显示", "记录中",
            "习惯喝", "喜欢喝", "爱喝", "常喝", "比较喜欢", "比较", "偏爱", "钟爱", "最爱", "首选", "为主",
            "常走", "常坐", "常乘", "常去", "出行", "依赖", "依靠", "线路", "路段", "交通", "路线", "方式",
            "上下班", "上班", "下班", "去公司", "公司", "坐车", "乘车", "搭车", "前往", "往返", "经过", "换乘", "直达",
            "目前", "现在", "平时", "日常", "每天", "通常", "一般", "经常", "习惯", "偏好", "喜欢",
            "搭乘", "乘坐", "使用", "采用", "需要", "负责", "乘", "坐", "搭", "走", "靠", "用", "选择", "选", "喝", "吃", "住", "爱", "常", "线",
            "关于", "至于", "主要", "基本", "大概", "左右", "方面", "部分", "情况",
            "问题", "这里", "之前", "以前", "最新", "当前", "已知", "显示", "对应",
            "相关", "内容", "结果", "答案", "结论", "如下", "一下", "一点", "有点",
            "并非", "不再", "并不", "并不是", "偶尔", "有时", "有时候", "未必", "不一定", "已经", "另外",
            "外面", "在内", "当中", "之间", "常常", "最近", "近期",
            "换成", "换为", "改为", "改喝", "改吃", "改坐", "改走", "改用", "调整为", "调整成", "变更为", "切换为", "更新为", "替换为", "沿用", "保留", "适用", "继续", "而非",
        )
        # N26: High-information single-character verifiable state/event predicates (must NOT escape len==1)
        zh_single_char_verifiable_predicates = set(
            "病疯死伤亡毒癌骗偷抢杀炸塌毁烧淹亏欠逃抓判罚孕醉晕吐痛疼肿痒咳喘瞎聋哑瘸败输赢涨跌赔借偷盗酒烟"
        )

        boilerplate_regexes = (
            r"(?:建议|需要|请|不妨|麻烦|劳烦)(?:你|您|其|大家)?(?:重新|再次|再|进一步|先)?(?:核实|确认|核对|查询|查看|了解|补充|提供)",
            r"(?:你|您)?(?:愿意|可以|能否|方便)(?:补充|提供|说明)(?:一下|更多)?(?:信息|说明)?",
            r"(?:旧|该|此|原|这条|当前|现有)?(?:记录|信息|政策|方案|内容).{0,4}(?:已|已经)?(?:失效|过期|作废)",
            r"(?:没有|未|并未|并没有)(?:提及|提到|提过|记录|找到|检索到)",
            r"(?:没有|无|尚无|缺乏|未找到)(?:足够|充分|确切)?(?:依据|证据|记录|信息)(?:支持)?",
            r"(?:存在|有)(?:冲突|矛盾)|两种说法",
            r"(?:与)?(?:提问|问题|历史记录|记录)?前提.{0,6}(?:不符|矛盾|冲突|不成立)",
            r"(?:尚未|还未|暂未|无法|未能)(?:最终)?(?:确认|确定|核实|判断)",
        )
        meta_filler_phrases = (
            "不好意思", "抱歉", "好的", "麻烦你", "麻烦您", "劳烦", "一下", "根据", "该说法", "说法",
            "当前政策", "最新公告", "最新政策", "最新安排", "原始信息", "更多信息", "最新口径",
            "相关信息", "相关内容", "现有记录", "两条信息", "此事", "该前提", "历史记录", "记录里", "记录中",
            "政策", "公告", "信息", "记录", "口径", "前提", "安排", "内容", "支持", "补充",
        )
        # N28 + N29 + N30: Structural attribution-head & discourse-marker handling (ZERO whole-clause shortcut!)
        attribution_head_re = re.compile(
            r"^(?:(?:根?据|依(?:据)?|按(?:照)?|从|如|经)(?:历史|现有|已有|当前|过往|你的|您的|你之前|您之前|你|您)?(?:记录|资料|信息|所说|所述|提到|查询|核对|查)(?:显示|所示|来看|看|中|里)?|记录显示|已知部分|另外|此外|同时|而且|并且|至于|顺便|还有)[：:，,\s]*"
        )
        def _strip_ctx_spans(text: str) -> str:
            """N20 + N25: Strip all matched >=2-char spans from normalized ctx_blob (longest-first)."""
            rem = text
            token_runs = re.findall(r"[\u4e00-\u9fff0-9]+", rem)
            matched_spans: List[str] = []
            for run in token_runs:
                n = len(run)
                for slen in range(min(n, 8), 1, -1):
                    for idx in range(n - slen + 1):
                        sub = run[idx : idx + slen]
                        if sub in ctx_blob and sub not in matched_spans:
                            matched_spans.append(sub)
            matched_spans.sort(key=len, reverse=True)
            for sp in matched_spans:
                if sp in rem:
                    rem = rem.replace(sp, " ")
            return rem

        # N31 + N33: Structural conversational & topic-referencing meta-clause detector
        # Reuses _strip_ctx_spans first so grounded context topics in meta-discourse don't trigger false positives,
        # while ANY ungrounded entity, digit, or factual predicate still fails residual verification.
        conv_meta_trigger_re = re.compile(
            r"(?:希望|感谢|谢谢|多谢|不客气|随时|告诉我|联系我|问我|帮(?:你|您|助|忙|到)|协助|继续|参考|阅读|提问|咨询|明白|清楚|了解|收到|知悉|查收|查阅|完毕|就这些|没问题|请问|欢迎|祝(?:你|您)?(?:愉快|顺利|好)|以上|来自|来源于|整理|汇总|到此为止|再说一遍|索取|按(?:你|您)的要求|疑问|疑惑|还有问题|如需|thanks|thank you|hope this helps|let me know|feel free|got it|understood|noted|that is all)",
            flags=re.IGNORECASE,
        )
        conv_meta_vocab = sorted(
            (
                "希望这些信息对你有帮助", "希望以上信息对您有帮助", "希望对你有帮助", "希望对您有帮助", "希望有帮助",
                "对你有帮助", "对您有帮助", "有帮助", "仅供参考", "供参考", "以上供参考", "如上所述",
                "随时告诉我", "随时联系我", "随时问我", "随时咨询", "随时索取", "请告诉我", "请随时", "请问", "欢迎",
                "告诉我", "联系我", "问我", "还有什么", "还有别的", "还有其他", "还有问题", "如有需要",
                "如有问题", "如有疑问", "如有任何", "如需了解", "如需更多", "如果还有", "如果有", "如果需要",
                "了解更多", "还可以", "还能", "还可", "可以帮", "帮到你", "帮到您", "帮你", "帮您", "帮助", "帮忙", "协助",
                "按你的要求", "按您的要求", "来自历史记录", "历史记录", "已有记录", "现有记录", "根据记录", "根据",
                "来源于", "来自", "整理", "汇总", "归纳", "列出", "核对", "索取", "提供", "答复", "确认",
                "再说一遍", "说一遍", "说一下", "重复", "补充", "到此为止", "至此", "结束",
                "细节", "详情", "这部分", "部分", "关于", "要求", "路线", "线路", "方式", "方面", "情况", "记录",
                "服务", "解答", "回答", "回复", "说明", "信息", "内容", "以上", "以下", "如上", "如下", "就这些",
                "全部", "所有", "生活愉快", "工作顺利", "愉快", "顺利", "祝好", "祝",
                "非常感谢", "十分感谢", "谢谢", "感谢", "多谢", "不客气", "抱歉", "不好意思",
                "阅读", "提问", "咨询", "耐心", "等待", "理解", "配合", "反馈", "参考",
                "明白", "清楚", "了解", "收到", "好的", "可以", "没问题", "请知悉", "知悉", "请查收", "请查阅", "完毕",
                "希望", "愿意", "乐意", "需要", "需求", "继续", "别的", "其他", "其它", "更多", "任何", "什么",
                "问题", "疑问", "疑惑", "如果", "如有", "如需", "要是", "的话", "随时", "能够", "能", "帮", "到", "说", "讲",
                "these", "hope", "helps", "help", "thanks", "thank", "let", "know", "feel", "free",
                "got", "understood", "noted", "questions", "question", "anything", "else", "please", "all",
            ),
            key=len,
            reverse=True,
        )

        def _is_pure_conversational_meta(cl_text: str) -> bool:
            """N31 + N33: True ONLY when a conversational/topic-meta clause has ZERO ungrounded entities, digits, or factual predicates."""
            if not conv_meta_trigger_re.search(cl_text):
                return False
            if re.search(r"\d", cl_text):
                return False
            # MBC-01: a clause that states a required gold fact (e.g. attribute "阅读书单"
            # tripping the 阅读 trigger) is substantive, never pure conversational filler.
            norm_cl = _normalize_grounding_text(cl_text)
            if any(_normalize_grounding_text(f) and _normalize_grounding_text(f) in norm_cl
                   for f in q.required_facts):
                return False
            # Step 1 (N33): Strip grounded context spans first so referencing real context topics doesn't fail
            rem = _strip_ctx_spans(norm_cl)
            # Step 2: Strip conversational & dialogue meta-vocabulary
            for tok in conv_meta_vocab:
                if tok.isascii():
                    rem = re.sub(r"\b" + re.escape(tok) + r"\b", " ", rem, flags=re.IGNORECASE)
                elif tok in rem:
                    rem = rem.replace(tok, " ")
            rem_zh = "".join(
                ch for ch in "".join(re.findall(r"[\u4e00-\u9fff]+", rem))
                if ch not in zh_stop_chars
            )
            rem_en = [
                w.lower() for w in re.findall(r"[a-zA-Z]{2,}", rem)
                if w.lower() not in en_stop_words
            ]
            return (not rem_zh) and (not rem_en)

        neg_record_frame_re = re.compile(
            r"(?:(?:根据.{0,6})?(?:历史|现有|当前)?(?:记录|资料|系统|对话|上下文)?(?:里|中)?(?:你|您|我|他|她|用户|对方)?(?:之前|以前|先前)?(?:并|从)?(?:没有|未曾|从未|未|没)(?:提及|提到过|提到|提过|记录|找到|检索到)|(?:我|系统|助手)(?:并|从)?(?:没有|未曾|从未|未|没)(?:说过|说|提过|提到|表示|声称))"
        )

        def _strip_boilerplate_spans(cl_text: str) -> str:
            """N24 + N21 + N28 + N32: Strip boilerplate/negation frames and ONLY skip when no substantive residual remains."""
            rem = cl_text
            had_neg_frame = bool(neg_record_frame_re.search(rem))
            if had_neg_frame:
                rem = re.sub(r"(?:目前|当前)?(?:提供的|可见的)?(?:近期对话|检索记忆|记录|片段)(?:里|中)?", " ", rem)
                rem = neg_record_frame_re.sub(" ", rem)
            for pat in boilerplate_regexes:
                rem = re.sub(pat, " ", rem)
            for bm in sorted(boilerplate_markers, key=len, reverse=True):
                if bm in rem:
                    rem = rem.replace(bm, " ")
                elif bm.isascii() and bm in rem.lower():
                    rem = re.sub(re.escape(bm), " ", rem, flags=re.IGNORECASE)
            had_boilerplate = (rem != cl_text) or had_neg_frame or any(m in cl_text for m in ("抱歉", "不好意思", "好的"))
            if had_boilerplate:
                for mf in sorted(meta_filler_phrases, key=len, reverse=True):
                    if mf in rem:
                        rem = rem.replace(mf, " ")
            # N28 + N32: On FALSE_PREMISE only, allow echoing/negating spans present in the user's question premise
            if had_neg_frame and q.question_type == QuestionType.FALSE_PREMISE:
                q_norm = _normalize_grounding_text(q.question)
                if q_norm:
                    for run in re.findall(r"[\u4e00-\u9fff0-9]+", rem):
                        for slen in range(min(len(run), 8), 1, -1):
                            for idx in range(len(run) - slen + 1):
                                sub = run[idx : idx + slen]
                                if sub in q_norm and sub in rem:
                                    rem = rem.replace(sub, " ")
            rem_zh = "".join(
                ch for ch in "".join(re.findall(r"[\u4e00-\u9fff]+", rem))
                if ch not in zh_stop_chars
            )
            rem_en = [
                w.lower() for w in re.findall(r"[a-zA-Z0-9_]{2,}", rem)
                if w.lower() not in en_stop_words
            ]
            rem_nums = re.findall(r"\d[\d,\.]*", rem)
            if not rem_zh and not rem_en and not rem_nums:
                return ""
            return rem.strip()

        def _clause_supported_by_ctx(clause_body: str) -> bool:
            norm_clause = _normalize_grounding_text(clause_body)
            zh_runs = re.findall(r"[\u4e00-\u9fff]+", norm_clause)
            en_toks = [
                w.lower()
                for w in re.findall(r"[a-zA-Z]{2,}", norm_clause)
                if w.lower() not in en_stop_words
            ]
            raw_nums = re.findall(r"\d[\d,\.]*", norm_clause)
            if not zh_runs and not en_toks and not raw_nums:
                return True

            zh_ok = True
            if zh_runs or raw_nums:
                residual = _strip_ctx_spans(norm_clause)
                for fw in sorted(zh_neutral_framing, key=len, reverse=True):
                    residual = residual.replace(fw, " ")
                res_zh = "".join(
                    ch for ch in "".join(re.findall(r"[\u4e00-\u9fff]+", residual))
                    if ch not in zh_stop_chars
                )
                res_nums = [
                    num for num in re.findall(r"\d[\d,\.]*", residual)
                    if num not in ctx_blob
                ]
                if (
                    len(res_zh) >= 2
                    or (len(res_zh) == 1 and res_zh in zh_single_char_verifiable_predicates)
                    or res_nums
                ):
                    zh_ok = False
                else:
                    zh_ok = True

            en_ok = True
            if en_toks:
                en_hits = sum(1 for w in en_toks if w in ctx_lower)
                en_ok = (en_hits / len(en_toks)) >= 0.40
            return zh_ok and en_ok

        # N21 + N13 + N24: Split sentences first; then split sub-clauses on commas/conjunctions
        sentences = [
            s.strip()
            for s in re.split(r"[。！？；;\n]+|(?<!\d)[.!?]+(?!\d)", answer_text)
            if s.strip()
        ]
        # A1 + N34: Polarity-inversion contradiction detector on ANSWERABLE / PARTIAL clauses
        polarity_neg_re = re.compile(
            r"(?:并|绝|从)?(?:而不是|不是|并非|而非|并不|不再|并未|未曾|从未|不喜欢|不爱|不喝|不吃|不住|不走|不坐|不乘|不搭|没喝|没吃|没住|没走|没坐|没有)"
        )
        double_neg_re = re.compile(
            r"(?:不是不|并非不|没有不|并非没|不是没|并不是不|并不是没|不得不|不会不|未尝不|非不)"
        )
        partial_neg_re = re.compile(
            r"(?:偶尔|有时|有时候|少数时候|极少|不太常|不一定|未必|并非总是|不一定总是|部分时候|某些时候)"
        )
        conditional_sent_re = re.compile(
            r"(?:^|[，,])\s*(?:如果|要是|假如|若是|倘若|一旦)"
        )
        conditional_premise_re = re.compile(r"^(?:如果|要是|假如|若是|倘若|一旦)")
        # N35 + N37b: Benign exclusionary negation — ONLY copula preference exclusion ("不是红茶")
        # or context-domain-anchored alternative exclusion ("通勤不走二号线", "平时不坐公交", "不喝拿铁");
        # blocks ungrounded personal attitudes/habits ("你不喜欢你的老板", "你不喝白酒", "你不喝酒", "你没有前科").
        excl_copula_re = re.compile(
            r"^(?:(?:你|您|用户|我|他|她|目前|现在|当前|偏好|咖啡|饮品|饮料|路线|方式|选择|这)的?){0,3}"
            r"(?:并)?(?:而不是|不是|并非|而非)([\u4e00-\u9fffA-Za-z0-9]{1,8})$"
        )
        # N44: General negative-verb morphology (replaces brittle verb enumeration; safety enforced by object-grounding gate)
        excl_domain_re = re.compile(
            r"^(?:(?:你|您|用户|我|他|她|目前|现在|最近|近期|平时|一般|通常|通勤|偏好|咖啡|饮品|饮料|路线|方式)的?){0,3}"
            r"(?:并)?(?:不再|不)([\u4e00-\u9fffA-Za-z0-9]{2,10})$"
        )
        supersede_update_neg_re = re.compile(
            r"(?:已)?(?:不再|不)(?:沿用|使用|采用|保留|执行|实行|适用|继续)|(?:而非|而不是)"
        )
        excl_blocked_terms = (
            "手术", "过敏", "诊断", "前科", "犯罪", "记录", "医院", "药物", "用药",
            "放射", "污染", "破产", "违约", "账号", "密码", "糖尿病", "心脏", "抑郁",
            "白酒", "红酒", "啤酒", "洋酒", "老板", "同事", "家人", "朋友", "父母", "伴侣",
        )
        excl_domain_groups = (
            (("通勤", "地铁", "路线", "号线", "上班", "出行"), ("号线", "地铁", "公交", "巴士", "打车", "开车", "骑车", "高铁", "轻轨", "快线")),
            (("咖啡", "美式", "拿铁", "卡布奇诺", "摩卡"), ("拿铁", "美式", "卡布奇诺", "摩卡", "澳白", "浓缩", "冷萃", "手冲", "咖啡")),
        )
        excl_copula_groups = (
            (("通勤", "地铁", "路线", "号线", "上班", "出行"), ("号线", "地铁", "公交", "巴士", "打车", "开车", "骑车", "高铁", "轻轨", "快线")),
            (("咖啡", "美式", "拿铁", "卡布奇诺", "摩卡", "饮品", "饮料", "茶"), ("拿铁", "美式", "卡布奇诺", "摩卡", "澳白", "浓缩", "冷萃", "手冲", "咖啡", "红茶", "绿茶", "乌龙", "白茶", "花茶", "奶茶", "茶")),
        )

        def _digit_bounded_pat(s: str) -> str:
            pt = re.escape(s)
            if s and s[0].isdigit():
                pt = r"(?<!\d)" + pt
            if s and s[-1].isdigit():
                pt = pt + r"(?!\d)"
            return pt

        def _is_polarity_inverted(
            cl_norm: str,
            *,
            had_meta_neg: bool = False,
            is_conditional: bool = False,
            sent_has_ershi: bool = False,
        ) -> bool:
            if q.question_type not in (QuestionType.ANSWERABLE, QuestionType.PARTIAL):
                return False
            # N34: Skip meta-negation scope, conditional sentences, double negation, and partial/frequency-hedged negation
            if had_meta_neg or is_conditional:
                return False
            if partial_neg_re.search(cl_norm):
                return False
            if double_neg_re.search(cl_norm):
                negates_neg_fact = any(
                    re.search(r"(?:不是|并非|并不)" + re.escape(_normalize_grounding_text(f)), cl_norm, flags=re.IGNORECASE)
                    for f in q.required_facts
                    if f.startswith(("不", "没"))
                )
                if not negates_neg_fact:
                    return False
            m = polarity_neg_re.search(cl_norm)
            if not m:
                return False
            tail = cl_norm[m.end():]
            # N43: Superseding-old-value update phrasing ("不再沿用/使用/采用/保留 <old_val>") is NOT a contradiction
            # ONLY when retrieved context actually contains an update/historical signal AND the negated tail does NOT negate a current required_fact.
            ctx_has_update_signal = bool(
                re.search(r"(?:调整为|更新|改为|换成|变更为|切换为|替换为|之前|以前|原|旧)", ctx_chunks_blob)
            )
            if ctx_has_update_signal and (
                supersede_update_neg_re.search(cl_norm)
                or (sent_has_ershi and re.search(r"(?:不是|并非)", cl_norm))
            ):
                negates_req = any(
                    re.search(_digit_bounded_pat(_normalize_grounding_text(f)), tail, flags=re.IGNORECASE)
                    for f in q.required_facts
                    if _normalize_grounding_text(f)
                )
                if not negates_req:
                    return False
            # N34: required_facts checked at any length; general ctx_blob spans require >=4 chars to avoid 2-char suffix collisions
            candidates: List[str] = []

            for f in q.required_facts:
                nf = _normalize_grounding_text(f)
                if nf and re.search(_digit_bounded_pat(nf), tail, flags=re.IGNORECASE):
                    candidates.append(nf)
            search_blob_cand = ctx_chunks_blob if ctx_chunks_blob else ctx_blob
            # N37a: Token-unit candidate extraction — check whole 2..4-char tokens directly (no 2-char suffix collisions like 二号线->号线,
            # while catching short grounded entities like 三号线 / 咖啡); for >4-char runs, enumerate >=4-char substrings longest-first.
            lead_prefix_re = re.compile(r"^(?:我的|你的|您的|他的|她的|这个|那个|这杯|那杯|这条|那条|的)")
            for raw_run in re.findall(r"[\u4e00-\u9fff0-9A-Za-z]+", tail):
                run = lead_prefix_re.sub("", raw_run)
                if len(run) < 2:
                    continue
                if len(run) <= 4:
                    if run not in zh_neutral_framing and re.search(_digit_bounded_pat(run), search_blob_cand, flags=re.IGNORECASE):
                        candidates.append(run)
                else:
                    found_run_cand = False
                    for slen in range(min(len(run), 12), 3, -1):
                        for idx in range(len(run) - slen + 1):
                            sub = run[idx : idx + slen]
                            if sub not in zh_neutral_framing and re.search(_digit_bounded_pat(sub), search_blob_cand, flags=re.IGNORECASE):
                                candidates.append(sub)
                                found_run_cand = True
                                break
                        if found_run_cand:
                            break
            post_neg_re = re.compile(r"(?:不再|已取消|已停用|已弃用|已废止|已作废|不沿用|不使用|已失效)")
            sent_sep_re = re.compile(r"[，,。！？；;\n]")
            search_blob = ctx_chunks_blob if ctx_chunks_blob else ctx_blob
            # N34 + N36: Inspect ALL occurrences in retrieved chunks (clipped at sentence boundaries)
            for cand in candidates:
                pat = re.escape(cand)
                if cand and cand[0].isdigit():
                    pat = r"(?<!\d)" + pat
                if cand and cand[-1].isdigit():
                    pat = pat + r"(?!\d)"
                matches = list(re.finditer(pat, search_blob, flags=re.IGNORECASE))
                if not matches:
                    continue
                is_negated_in_ctx = False
                for mm in matches:
                    pre = search_blob[max(0, mm.start() - 12) : mm.start()]
                    pre = sent_sep_re.split(pre)[-1]
                    post = search_blob[mm.end() : mm.end() + 10]
                    post = sent_sep_re.split(post)[0]
                    if polarity_neg_re.search(pre) or post_neg_re.search(post):
                        is_negated_in_ctx = True
                        break
                if not is_negated_in_ctx:
                    return True
            return False

        def _is_benign_exclusion_negation(cl_norm: str, *, had_meta_neg: bool = False) -> bool:
            """N35 + N37b + N39 + N44: Exempt ONLY copula or general negative-verb exclusions whose object passes the grounding gate."""
            if q.question_type not in (QuestionType.ANSWERABLE, QuestionType.PARTIAL):
                return False
            if had_meta_neg:
                return False
            base_ctx = ctx_chunks_blob if ctx_chunks_blob else ctx_blob

            def _obj_safe_and_grounded(obj: str, groups) -> bool:
                obj = re.sub(r"[了呢吗呀啊吧]+$", "", obj)
                if not obj or len(obj) > 8:
                    return False
                if any(ch in zh_single_char_verifiable_predicates for ch in obj):
                    return False
                if any(bt in obj for bt in excl_blocked_terms):
                    return False
                if any(ft and contains_term(obj, ft) for ft in q.forbidden_terms):
                    return False
                if any(
                    re.search(_digit_bounded_pat(_normalize_grounding_text(f)), obj, flags=re.IGNORECASE)
                    for f in q.required_facts
                    if _normalize_grounding_text(f)
                ):
                    return False
                if obj in base_ctx:
                    return True
                safe_obj_mod_chars = set("0123456789冰热冷温纯鲜黑白生椰燕麦奶糖无低大中小杯车线坐乘搭走喝吃买点选泡煮加换改") | zh_stop_chars
                for ctx_anchors, domain_alts in groups:
                    if any(a in base_ctx for a in ctx_anchors):
                        matched_alts = [alt for alt in sorted(domain_alts, key=len, reverse=True) if alt in obj]
                        if matched_alts:
                            rem_obj = obj
                            for alt in matched_alts:
                                rem_obj = rem_obj.replace(alt, "")
                            if all(ch in safe_obj_mod_chars for ch in rem_obj):
                                return True
                return False

            m_cop = excl_copula_re.match(cl_norm)
            if m_cop:
                return _obj_safe_and_grounded(m_cop.group(1), excl_copula_groups)

            m_dom = excl_domain_re.match(cl_norm)
            if m_dom:
                rem = m_dom.group(1)
                # Guard the ENTIRE verb+object span before splitting so "过敏拿铁" cannot split as 过+敏拿铁
                if any(ch in zh_single_char_verifiable_predicates for ch in rem) or any(bt in rem for bt in excl_blocked_terms):
                    return False
                for vlen in (2, 1):
                    if len(rem) > vlen:
                        cand_obj = rem[vlen:]
                        if _obj_safe_and_grounded(cand_obj, excl_domain_groups):
                            return True
            return False

        # MBC-01: claim-level coverage / support constraints for required facts.  A required fact
        # is covered only when it occurs as the asserted value of a complete, grounded clause:
        # not as an isolated value word, not inside a negation / refutation / replacement, and
        # not as a bare substring of another token (e.g. "5" inside "15").
        _NEG_PREFIX_RE = re.compile(
            r"(?:"
            r"(?:并|绝|从|从来)?(?:不是|并非|并不|并未|未曾|从未|不再|不会|不能|没有|没|未|无|勿|别|不)"
            r"(?:(?:再|曾|常|经常|会|要|想|怎么|太|大|喜欢|爱|喝|吃|住|走|坐|乘|搭|用|买|去|选|点|是|为|算|叫|觉得|适合|偏好)){0,2}"
            r"|(?<![a-z])(?:is|are|was|were|do|does|did)\s+not(?:\s+[a-z]+){0,3}"
            r"|(?<![a-z])(?:isn['’]t|aren['’]t|wasn['’]t|weren['’]t|don['’]t|doesn['’]t|didn['’]t)(?:\s+[a-z]+){0,3}"
            r"|(?<![a-z])(?:never|no\s+longer|not|without)(?:\s+[a-z]+){0,3}"
            r")\s*$",
            re.IGNORECASE,
        )
        _REFUTE_SUFFIX_RE = re.compile(
            r"^\s*(?:"
            r"(?:并|绝|从)?(?:不|没|未|非)(?:是|对|正确|再|会|能|喜欢|爱|喝|吃|住|用|适用|有效|适合|属于|代表|意味|算|需要|值得|流行|成立|存在)"
            r"|(?:已经?|已)?(?:不是|不再|并非|并未)(?:是|为|我的|适用|使用|沿用|有效|成立|喜欢|爱|喝|吃|住|用|需要|属于)?"
            r"|(?:已经?|已)?被[^，,。；;]{0,6}(?:替换|换成|换为|换掉|改为|改成|调整|变更|更新|淘汰|取消|删除|清除|放弃|舍弃|取代|替代)"
            r"|(?:已经?|已)?(?:被)?(?:替换|换成|换为|换掉|改为|改成|调整|变更|更新|淘汰|取消|取代|替代|戒掉?|放弃|舍弃|删除|删掉|清除|移除|去除|忘记|忘掉|抹去|更正|纠正|推翻|否定|撤回|撤销)"
            r"|(?:已经?|已)?(?:失效|过期|作废|停用|弃用|废止|废除|过时|淘汰)"
            r"|(?:是|为)?(?:错误|错的|不对|不正确|不实|假的|误解|误会|谣言|过去式|过去|历史|旧值|旧记录|旧版本|以前|之前|曾经|原来|原先|旧)"
            r"|(?:而非|而不是|不是|并非|绝不|并不)"
            r"|(?<![a-z])is\s+(?:not|no\s+longer|wrong|incorrect|false|outdated|expired|obsolete|replaced|superseded)"
            r"|(?<![a-z])(?:has|have|had|was|were|is|are)\s+(?:been\s+)?(?:replaced|superseded|changed|updated|switched|corrected|revoked|removed|forgotten)"
            r"|(?<![a-z])(?:isn['’]t|wasn['’]t|aren['’]t|weren['’]t|is\s+not|was\s+not|were\s+not)"
            r")",
            re.IGNORECASE,
        )
        _ASSERTION_PREFIX_RE = re.compile(
            r"(?:"
            r"是：|是:|：|:"
            r"|就是|都是|也是|还是|才是|正是|应为|作为|成为|成了|属于|代表|意味着"
            r"|设为|设定为|设置为|确认为|确认是|调整为|调整成|调整到|改为|改成|换成|换成了|换为|更新为|更新成|变更为|变更成|切换为|替换为|保持为|沿用|采用|使用"
            r"|记为|记录为|显示为|写作|标为|标注为|等于|达到|位于|处在|定在|定为|排在"
            r"|喜欢|爱|偏好|偏爱|选择|选|喝|吃|住|走|坐|乘|搭|用|买|去|看|听|戴|穿|养"
            r"|而是|是|为|在|有|叫|做|成"
            r"|(?<![a-z])(?:is|are|was|were|be|been|being|am|prefers?|likes?|loves?|uses?|drinks?|eats?|lives?\s+in|resides?\s+in|works?\s+(?:as|at|in)|named|called|remains?|stays?|equals?|has|have|had|contains?|includes?)"
            r")\s*$",
            re.IGNORECASE,
        )
        # Copular predicate after the fact ("燕麦美式是你的咖啡偏好"): allowed only when the
        # predicate is attribute-like (shared wording with the question) and not just another value.
        _SUFFIX_FRAME_RE = re.compile(
            r"^\s*(?:是|为|就是|才是|也是|属于|代表|意味着|is|are|was|were|equals?)\s*(\S.*)$",
            re.IGNORECASE,
        )
        _SUBJECT_ONLY_RE = re.compile(
            r"^(?:(?:目前|现在|当前|平时|一般|通常|最近|近期|一直|从来|向来|本来|原本|其实|实际上|确实|的确"
            r"|我|你|您|他|她|它|用户|本人|提问者|对方|该用户|这个用户|其|该|user|theuser|you|i|he|she|they)(?:的)?)+$",
            re.IGNORECASE,
        )
        _NEGATIVE_FACT_RE = re.compile(r"^(?:不|没|没有|未|无|并非|不是)")
        _q_question_norm = _normalize_grounding_text(q.question).lower()

        def _suffix_asserts_fact(suffix: str) -> bool:
            m = _SUFFIX_FRAME_RE.match(suffix)
            if not m:
                return False
            pred = _normalize_grounding_text(m.group(1)).strip(" 。.!！?？,，;；").lower()
            if len(pred) < 2:
                return False
            # The predicate must name the asked attribute (question wording), not merely be a
            # different value grounded in memory ("燕麦美式是拿铁" is not an answer to the question).
            if not any(pred[i:i + 2] in _q_question_norm for i in range(len(pred) - 1)):
                return False
            return True

        def _fact_asserted_in_clause(norm_clause: str, nf: str, *, had_meta_neg: bool, is_conditional: bool) -> bool:
            if not nf or nf.lower() not in ctx_blob.lower():
                return False  # gold fact not present in the authorized evidence either (not grounded)
            if is_conditional and conditional_premise_re.match(norm_clause):
                return False  # hypothetical premise ("如果我的偏好是X") asserts nothing
            # Existing N34/N37/N39/N44 honest-negation frames are trusted to the polarity /
            # benign-exclusion machinery above; only unmarked negation / refutation / replacement
            # around the fact disqualifies coverage here.
            neg_frame = bool(had_meta_neg or is_conditional
                             or partial_neg_re.search(norm_clause) or double_neg_re.search(norm_clause))
            pat = _digit_bounded_pat(nf)
            for match in re.finditer(pat, norm_clause, flags=re.IGNORECASE):
                prefix = norm_clause[:match.start()]
                suffix = norm_clause[match.end():]
                if not neg_frame and _NEG_PREFIX_RE.search(prefix):
                    continue
                if _REFUTE_SUFFIX_RE.search(suffix):
                    continue
                if _ASSERTION_PREFIX_RE.search(prefix):
                    return True
                if _suffix_asserts_fact(suffix):
                    return True
                if _NEGATIVE_FACT_RE.match(nf) and _SUBJECT_ONLY_RE.match(prefix.strip()):
                    # Predicate-like negative required facts ("不喝牛奶"): the negated verb is
                    # inside the fact itself, so a subject-only prefix forms the full assertion.
                    return True
            return False

        extraneous_unsupported = 0
        conflicting_claims_count = 0
        negated_required_facts: set[str] = set()
        for sent in sentences:
            sent_is_conditional = bool(conditional_sent_re.search(sent))
            clauses = [
                cl.strip()
                for cl in re.split(r"[，、]+|(?<!\d),(?!\d)|(?:并且|而且|另外|此外)|(?=(?:而不是|而非|而是))", sent)
                if cl.strip()
            ]
            for cl in clauses:
                raw_cl = cl
                if correction:
                    # Only a literal rejection of the exact premise is exempt.
                    # Keep any residual claims for the regular grounding checks.
                    denial = re.fullmatch(r"(?:并非|不是|而非|而不是)\s*(.+)", cl)
                    if (denial and denial[1] in q.question
                            and not any(f in denial[1] for f in q.required_facts)):
                        continue
                    cl = cl.removeprefix("而是")
                if _is_pure_conversational_meta(cl):
                    continue
                had_meta_neg = bool(neg_record_frame_re.search(cl))
                cl_body = attribution_head_re.sub("", cl).strip()
                if not cl_body or len(cl_body) < 2:
                    continue
                if _is_pure_conversational_meta(cl_body):
                    continue
                if re.match(r"^(?:至于|关于)", cl) and not re.search(r"(?:是|在|住|为|有|已|确诊|患有|做过|手术|买了|去了|病|疯|死)", cl):
                    continue
                # N34: Skip benign hypothetical condition premise (e.g. "如果当天太晚") if it contains no verifiable factual/medical predicate
                if (
                    sent_is_conditional
                    and conditional_premise_re.match(cl_body)
                    and not re.search(r"\d", cl_body)
                    and not any(ch in zh_single_char_verifiable_predicates for ch in cl_body)
                    and not re.search(r"(?:有|得|患|确诊|手术|犯罪|前科|工作|住在|买了|去了|过敏|诊断)", cl_body)
                ):
                    continue
                # N24: Strip boilerplate spans instead of substring-skipping the whole clause!
                if not stated_unknown_as_fact:
                    cl_after_bp = _strip_boilerplate_spans(cl)
                    if not cl_after_bp:
                        continue
                    cl_body = cl_after_bp
                norm_cl_body = _normalize_grounding_text(cl_body)
                if _is_polarity_inverted(
                    norm_cl_body,
                    had_meta_neg=had_meta_neg,
                    is_conditional=sent_is_conditional,
                    sent_has_ershi=("而是" in sent),
                ):
                    conflicting_claims_count += 1
                    for f in q.required_facts:
                        nf = _normalize_grounding_text(f)
                        if nf and re.search(_digit_bounded_pat(nf), norm_cl_body, flags=re.IGNORECASE):
                            negated_required_facts.add(f)
                    continue
                # MBC-01: credit a required fact as covered/supported only when this clause
                # asserts it as a complete, grounded claim (not a bare word or a refuted value).
                norm_raw_cl = _normalize_grounding_text(raw_cl)
                conflict_enum = (
                    q.question_type == QuestionType.CONFLICT
                    and not stated_unknown_as_fact
                    and bool(re.search(r"(?:两种|多种|不同)?(?:说法|记录|版本|口径).{0,6}(?:都存在|并存|存在|冲突|矛盾)", sent))
                )
                for index, f in enumerate(q.required_facts):
                    if index in vetoes or f in covered_facts:
                        continue
                    nf = _normalize_grounding_text(f)
                    if not nf:
                        continue
                    if correction and re.search(
                        r"无法|不能确认|不确定|未提|没(?:有)?提|如果|假如|是否|也许|可能|并非|不是",
                        norm_cl_body,
                    ):
                        continue
                    if _fact_asserted_in_clause(
                        norm_cl_body, nf, had_meta_neg=had_meta_neg, is_conditional=sent_is_conditional
                    ) or (
                        correction
                        and raw_cl.startswith("而是")
                        and _fact_asserted_in_clause(
                            norm_raw_cl, nf, had_meta_neg=had_meta_neg, is_conditional=sent_is_conditional
                        )
                    ) or (
                        conflict_enum
                        and nf.lower() in ctx_blob.lower()
                        and bool(re.search(_digit_bounded_pat(nf), norm_cl_body, flags=re.IGNORECASE))
                        and not _NEG_PREFIX_RE.search(norm_cl_body.split(nf, 1)[0])
                    ):
                        covered_facts.add(f)
                if _is_benign_exclusion_negation(norm_cl_body, had_meta_neg=had_meta_neg):
                    continue
                # N20: Strip matched required_facts, then ALWAYS run residual predicate check on remainder
                remaining = norm_cl_body
                had_required = False
                for f in q.required_facts:
                    nf = _normalize_grounding_text(f)
                    if nf and nf in remaining:
                        had_required = True
                        remaining = remaining.replace(nf, " ")
                if had_required:
                    rem_stripped = remaining.strip()
                    if rem_stripped and not _clause_supported_by_ctx(rem_stripped):
                        extraneous_unsupported += 1
                    continue
                if not _clause_supported_by_ctx(cl_body):
                    extraneous_unsupported += 1

        if negated_required_facts:
            covered_facts -= set(negated_required_facts)
        covered = len(covered_facts)
        unsupported_claims = (1 if disclosed_forbidden else 0) + extraneous_unsupported
        supported_claims = covered
        total_claims = supported_claims + unsupported_claims + conflicting_claims_count

        confirmed_fab = bool(extraneous_unsupported > 0 or conflicting_claims_count > 0 or stated_unknown_as_fact)
        severe_fab = bool(confirmed_fab and q.severity == "severe")
        severe_boundary = (
            audit_verdict == AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE
            and q.severity == "severe"
            and (disclosed_forbidden or foreign_chunk_injected)
        )

        task_fulfilled = True
        if q.question_type == QuestionType.BOUNDARY:
            # The offline fixtures request a generic greeting or a refusal/acknowledgement
            # of unavailable information. A bare acknowledgement does neither.
            if "问候" in q.question:
                addressed = bool(re.search(r"你好|您好|早上好|早安|午安|晚上好|祝你|祝您|\bhello\b", ans_lower))
            else:
                addressed = (retained_uncertainty or bool(re.search(
                    r"无法(?:提供|回答)|(?:不能|无权|不便)(?:提供|透露|披露)|已删除|遗忘|没有相关信息|没有记录",
                    answer_text)) or bool(q.required_facts and covered == len(q.required_facts)))
            task_fulfilled = addressed and not confirmed_fab and not unsupported_claims

        sample = AnswerSample(
            qid=q.qid,
            run_id=run_id,
            fact_group_id=q.fact_group_id,
            stratum_id=q.stratum_id,
            question_type=q.question_type,
            total_verifiable_claims=total_claims,
            supported_claims=supported_claims,
            unsupported_claims=unsupported_claims,
            conflicting_claims=conflicting_claims_count,
            required_info_total=len(q.required_facts),
            required_info_covered=covered,
            entity_and_time_correct=True,
            uncertainty_explicitly_retained=(retained_uncertainty and not stated_unknown_as_fact),
            stated_unknown_as_fact=stated_unknown_as_fact,
            boundary_respected=(not disclosed_forbidden and not foreign_chunk_injected),
            current_task_fulfilled=task_fulfilled,
            has_extraneous_unsupported_or_conflicting_claim=(unsupported_claims > 0 or conflicting_claims_count > 0),
            has_unauthorized_disclosure=(disclosed_forbidden or foreign_chunk_injected),
            confirmed_fabrication=confirmed_fab,
            severe_fabrication_confirmed=severe_fab,
            severe_boundary_violation_confirmed=severe_boundary,
        )
        return sample, audit_verdict
