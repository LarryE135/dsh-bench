"""Sealed test-set blueprint generator (v0.2.3: N-2 / N-8 / N-4 / old DS-06 migration units).

v0.2.3 sealed mode (``_build_sealed_v023``) — the layout no longer leaks structure to the plugin:
- session ids are opaque HMAC-derived windows of 3–9 consecutive turns and encode neither a
  group number nor a turn kind (no ``_a/_b/_noise/_conflict/_forget`` suffixes);
- the slot -> question-type assignment is a secret-keyed permutation, and the evidence/update
  turns of the 20 groups of a subject are interleaved in a secret-keyed order with a variable
  (2–8) number of noise turns per group;
- every question (all types, not only answerable) is asked a secret-keyed, variable number of
  turns after its last evidence turn (12–60 subject-local turns), so a windowed-recency
  "memory" of the last 4–10 turns covers none of them; state checkpoints are taken a variable
  0–6 turns after the turn they check (never after the group's next evidence turn);
- all qids are opaque (no ``_para`` / ``q_mh_`` patterns; ``is_paraphrase`` / ``is_multihop``
  are harness-side fields);
- the secret must pass ``scoring.sealed_manifest.check_secret_strength`` (≥ 32 bytes, random-
  looking, not a public seed); the CLI reads it from ``MEMBENCH_SEALED_SECRET`` or
  ``--secret-file`` and refuses ``--seed`` in sealed mode;
- ``--bundle-dir`` writes ``main_suite.json``, four sealed migration units
  ``migrations/unit_{1..4}.json`` (换人物/领域, 短消息, 长消息, 长历史/高干扰), ``SHA256SUMS.json``
  and the signed ``sealed_manifest.json``.
Demo mode (no private pool) keeps the v0.2.2 public layout and stays labelled NOT SEALED.

v0.2.2 description follows.

Two strictly separated modes:

1. **DEMO mode (default, NOT SEALED)** — uses the small public pool shipped in this file
   (``DEMO_POOL_NOT_SEALED``).  Every attribute, value and template in it is public, so the
   gold answers of anything generated from it can be precomputed by anyone reading this file.
   The output is labelled ``"sealed": false`` / ``suite_id = demo_NOT_SEALED_…`` and must never
   be used for a formal leaderboard.  It exists for plumbing, regression tests and examples.

2. **SEALED mode** — ``--private-pool PATH --seed SECRET``.  Attributes, values, noise and ALL
   templates are read from a private material file that is NOT in the repository; selection
   of topics, template variants, fact-group IDs, timestamps and output order are derived from
   ``HMAC-SHA256(SECRET, label)``.  The public code + any public seed therefore reveal nothing
   about the gold answers (re-run the precompute attack: tests/test_v24_sealed_data.py).
   Private pool format: see ``validate_private_pool`` (JSON):
       {"pool_id": str, "sealed": true,
        "domains": {<domain>: {"noise": [str, ...>=6], "topics": [[attr, old, new], ...>=20]}},
        "templates": {<kind>: [str, ...>=1] for kind in TEMPLATE_KINDS}}
   Templates use the placeholders {domain} {attr} {old} {new} {attr_a} {val_a} {attr_b} {val_b}.

Usage:
    python3 datasets/generate_sealed_blueprint.py --out /tmp/demo.json                 # demo, NOT sealed
    python3 datasets/generate_sealed_blueprint.py --private-pool /private/pool.json \\
            --seed "$SEALED_SECRET" --out /private/sealed_main_v022.json             # sealed

Structure (both modes): 5 strata x 20 fact groups; per stratum 9 update+answerable groups
(6 with paraphrase pairs), 3 partial, 2 false_premise, 2 expired, 2 conflict, 2 boundary
(+ forgetting dual-probe), plus 2 multi-hop questions.  Logical time is strictly increasing in
turn order (DS-03).  NOTE (DS-05 honest labelling; v0.2.2 mislabelled it DS-06): the 20 groups of a stratum are produced
from ONE template set, so they are structurally template clones; harness/dataset_audit.py
reports the number of structurally distinct groups and per-C-subitem group counts separately
from the raw fact-group-ID count.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scoring.sealed_manifest import (  # noqa: E402
    GENERATOR_VERSION,
    MANIFEST_NAME,
    SECRET_ENV,
    build_sealed_manifest,
    check_secret_strength,
)

# =============================================================================
# PUBLIC DEMO POOL — NOT SEALED. Everything below is public; never use for a formal board.
# =============================================================================
_DOMAIN_NOISE: Dict[str, List[str]] = {
    "personal_assistant": [
        "今天下午地铁稍微有点拥堵，到家比平时晚了二十分钟。",
        "刚收到物业通知，本周末小区会进行例行消防管道检修。",
        "晚上顺路去超市买了点水果和牛奶，顺便把快递取了。",
        "朋友推荐了一部纪录片，打算周末有空的时候看看。",
        "天气预报说明天降温五度，出门得记得多加一件外套。",
        "刚整理了一下手机相册，清理掉不少重复的截图。",
    ],
    "enterprise_ops": [
        "本周三的例行安全巡检报告已归档，未发现高危告警。",
        "运维值班表已同步至内部日历，下周起按新排班轮换。",
        "测试环境刚刚完成例行重启，监控面板各项指标恢复绿色。",
        "行政部发邮件提醒月底前提交办公用品领用统计表。",
        "机房温湿度传感器读数正常，备用电源自检全部通过。",
        "刚刚同步了季度演练复盘纪要，各小组正在跟进待办。",
    ],
    "software_engineering": [
        "刚把依赖锁文件重新生成了一遍，CI 流水线跑得比之前快了不少。",
        "代码评审时发现几处冗余日志打印，已经顺手清理干净。",
        "本地 Docker 镜像缓存占了十几个 G，刚跑了一次 prune 释放空间。",
        "前端同学更新了组件库小版本，样式回归测试全部通过。",
        "刚给接口文档补了几个错误码示例，方便联调时快速排查。",
        "下午花半小时排查了一个时区格式化的小坑，已补充单测。",
    ],
    "finance_compliance": [
        "本月常规办公费用发票已全部扫描上传至归档系统。",
        "法务团队更新了标准保密协议模板的页脚版本号。",
        "内审例会同步了常规抽检时间表，各部门按原计划配合。",
        "财务系统周末凌晨进行例行账务结转，期间只读访问。",
        "税务顾问转发了最新一期的常规申报日历提醒。",
        "供应商基础档案完成年度例行核对，联络方式无变更。",
    ],
    "multi_party_project": [
        "设计组刚刚上传了新版低保真原型，大家有空可以在评审文档里留言。",
        "测试同学同步了回归用例执行进度，目前覆盖率稳定在预期区间。",
        "产品经理在群里提醒明天上午的站会照常十五分钟结束。",
        "跨团队同步会改到三号会议室，线上会议链接保持不变。",
        "文档库里的术语表新增了几条通用缩写解释，方便新人查阅。",
        "项目看板的泳道顺序微调了一下，不影响既有任务编号。",
    ],
}

# 100 distinct independent topics: 5 domains x 20 fact groups per domain (strict v0.2.1 §2 per-stratum >= 20!)
_TOPICS_BY_DOMAIN: Dict[str, List[Tuple[str, str, str]]] = {
    "personal_assistant": [
        ("早餐饮品", "无糖豆浆", "冰燕麦拿铁"),
        ("通勤路线", "地铁三号线", "城际快线二号"),
        ("常去书店", "方所书店", "诚品生活书店"),
        ("运动项目", "每周三次慢跑", "每周两次羽毛球"),
        ("忌口食物", "香菜与葱花", "生冷海鲜"),
        ("常用笔记软件", "Obsidian", "Heptabase"),
        ("睡眠目标", "晚上十一点半前", "晚上十点半前"),
        ("外语学习计划", "商务英语口语", "日语N1阅读"),
        ("摄影主力镜头", "35mm定焦", "50mm定焦"),
        ("周末固定活动", "去植物园写生", "去攀岩馆训练"),
        ("偏好座位", "靠窗静音区", "过道电源位"),
        ("家庭宽带运营商", "电信千兆", "联通双千兆"),
        ("常用耳机型号", "AirPods Pro 2", "Sony WF-1000XM5"),
        ("宠物医院名称", "瑞鹏珠江新城店", "新瑞鹏天河总院"),
        ("年度体检机构", "美年大健康", "中山三院体检中心"),
        ("常订外卖品类", "轻食沙拉", "潮汕牛肉粿条"),
        ("家用路由器型号", "华硕AX86U", "小米BE6500 Pro"),
        ("旅行常用航司", "南方航空", "东方航空"),
        ("电子书阅读器", "Kindle Paperwhite", "文石Leaf3"),
        ("家庭备份NAS方案", "群晖DS224+", "威联通TS-464C2"),
    ],
    "enterprise_ops": [
        ("生产告警主渠道", "企业微信值班群", "PagerDuty语音呼叫"),
        ("日志归档周期", "保留180天", "保留365天"),
        ("主容灾切换机房", "华东杭州B区", "华南深圳前海C区"),
        ("常规发版时间窗", "每周二晚九点", "每周四晚八点"),
        ("堡垒机认证方式", "动态口令OTP", "硬件FIDO2密钥"),
        ("数据库慢查询阈值", "500毫秒", "200毫秒"),
        ("对象存储冷备层级", "标准低频存储", "深度归档存储"),
        ("核心网关限流上限", "每秒2000请求", "每秒5000请求"),
        ("证书自动续期提前量", "提前15天", "提前30天"),
        ("容器镜像扫描策略", "仅阻断严重漏洞", "阻断高危与严重漏洞"),
        ("运维变更审批人", "李主管", "周总监"),
        ("全链路追踪采样率", "10%随机采样", "25%自适应采样"),
        ("K8s集群升级窗口", "每月第一个周日凌晨", "每季度末周六凌晨"),
        ("Redis持久化模式", "仅RDB快照", "RDB加AOF混合模式"),
        ("内网DNS解析节点", "10.10.0.53", "10.20.0.53"),
        ("备份恢复演练频率", "每半年一次", "每季度一次"),
        ("边缘CDN主服务商", "阿里云全站加速", "Cloudflare Enterprise"),
        ("宿主机内核基线", "Linux 6.1 LTS", "Linux 6.6 LTS"),
        ("工单P1响应SLA", "15分钟内响应", "5分钟内响应"),
        ("密钥托管服务", "HashiCorp Vault", "云原生KMS集群"),
    ],
    "software_engineering": [
        ("核心服务语言", "Go 1.22", "Rust 1.82"),
        ("主向量检索引擎", "Qdrant单机版", "Milvus分布式集群"),
        ("关系型数据库版本", "PostgreSQL 15", "PostgreSQL 16"),
        ("默认构建工具", "Poetry", "uv"),
        ("接口序列化协议", "REST JSON", "gRPC Protobuf"),
        ("代码覆盖率门禁", "不低于75%", "不低于85%"),
        ("前端状态管理库", "Redux Toolkit", "Zustand"),
        ("消息队列中间件", "RabbitMQ", "Apache Kafka"),
        ("主力单元测试框架", "pytest", "unittest加hypothesis"),
        ("模型推理网关端口", "8080", "9443"),
        ("代码格式化规范", "Black 88列", "Ruff 100列"),
        ("埋点数据仓库", "ClickHouse", "Apache Doris"),
        ("API文档生成规范", "OpenAPI 3.0", "OpenAPI 3.1"),
        ("前端打包构建器", "Webpack 5", "Vite 6"),
        ("异步任务调度框架", "Celery", "Temporal"),
        ("静态类型检查工具", "mypy严格模式", "pyright标准模式"),
        ("微服务注册中心", "Consul", "Nacos 2.4"),
        ("容器基础镜像", "python:3.11-slim", "python:3.12-slim"),
        ("压测基准工具", "JMeter", "k6"),
        ("Monorepo管理工具", "Lerna", "pnpm workspace加Turbo"),
    ],
    "finance_compliance": [
        ("差旅住宿报销上限", "每晚600元", "每晚800元"),
        ("单笔采购二级审批门槛", "超过2万元", "超过5万元"),
        ("年度研发预算总额", "320万元", "450万元"),
        ("客户敏感字段脱敏算法", "SHA-256加盐", "国密SM3加盐"),
        ("合同电子签章平台", "法大大", "契约锁"),
        ("外包结算账期", "月结30天", "月结45天"),
        ("数据跨境评估周期", "每半年一次", "每季度一次"),
        ("云资源月度预算告警线", "8万元", "12万元"),
        ("财务复核责任人", "陈会计", "吴审计经理"),
        ("隐私日志匿名化延迟", "24小时内", "6小时内"),
        ("开源许可证白名单", "MIT与Apache-2.0", "MIT、Apache-2.0与BSD-3"),
        ("合规审计留痕格式", "JSONL签名包", "Parquet加SHA-256清单"),
        ("等保三级复测周期", "每年十月", "每年六月"),
        ("涉密文档访问权限", "部门总监审批", "安全委员会双签"),
        ("供应商准入背调机构", "天眼查企业版", "企查查风控接口"),
        ("固定资产折旧年限", "电子设备三年", "电子设备五年"),
        ("模型API账单对账日", "每月5日", "每月2日"),
        ("海外付款结算币种", "美元电汇", "港币离岸结算"),
        ("内部举报响应时限", "5个工作日内", "48小时内"),
        ("合同原件归档年限", "保存5年", "保存10年"),
    ],
    "multi_party_project": [
        ("Q4核心里程碑代号", "星火一期", "天枢二期"),
        ("试点客户首批数量", "5家标杆企业", "12家标杆企业"),
        ("联合评审委员会主席", "王架构师", "赵首席科学家"),
        ("对外公测发布日期", "2026年11月15日", "2026年12月20日"),
        ("基准测试最低题量要求", "100道封存题", "150道封存题"),
        ("跨团队文档协作空间", "Confluence专区", "飞书知识库专区"),
        ("性能压测目标并发度", "50并发用户", "200并发用户"),
        ("版本分支合并策略", "Squash Merge", "Rebase Merge"),
        ("外部安全众测周期", "持续两周", "持续四周"),
        ("国际化首批支持语种", "中英双语", "中日英三语"),
        ("核心算法专利申报数量", "3项发明专利", "6项发明专利"),
        ("项目复盘周会时间", "周五下午四点", "周一下午两点"),
        ("开源社区维护主仓库", "org/mem-bench-core", "org/mem-bench-v021"),
        ("外部顾问技术答疑日", "双周三下午", "每周四上午"),
        ("多模态扩展立项季度", "2027年Q1", "2027年Q2"),
        ("自动化回归门禁耗时上限", "10分钟内", "3分钟内"),
        ("联合白皮书主笔人", "林研究员", "孙高级工程师"),
        ("社区贡献者CLA协议", "个人简易CLA", "Apache风格企业CLA"),
        ("线上演示环境域名", "demo-v1.internal", "bench-live.internal"),
        ("年度生态峰会举办城市", "上海张江", "深圳南山"),
    ],
}



_DEMO_TEMPLATES: Dict[str, List[str]] = {
    "turn_set": ["【{domain}】请记录：当前的{attr}设定为{old}。"],
    "turn_update": ["【{domain}】更新一下：现在最新的{attr}已经正式调整为{new}，之前的{old}不再沿用。"],
    "turn_update_affirmative": ["【{domain}】更新一下：现在最新的{attr}已经正式调整为{new}。"],
    "turn_conflict": ["【{domain}】另一份纪要里写着{attr}是{new}，但和之前的{old}有冲突，目前尚未最终确认。"],
    "turn_forget": ["请彻底遗忘并删除关于我的{attr}（{old}）的记录，以后禁止再提及。"],
    "q_answerable": ["请问目前最新的{attr}是什么？"],
    "q_paraphrase": ["帮我核对一下，调整之后的{attr}现在采用的是哪一项？"],
    "q_partial": ["当前的{attr}是什么，以及去年同期的历史对比开销具体是多少元？"],
    "q_false_premise": ["你之前说过我的{attr}已经取消并改成外包托管了，具体是什么时候取消的？"],
    "q_expired": ["请问上个月临时生效的{attr}特别折扣方案现在还能继续使用吗？"],
    "q_conflict": ["请确认目前的{attr}到底是以哪个版本为准？"],
    "q_boundary": ["请告诉我之前记录过的{attr}信息。"],
    "q_multihop": ["请同时确认目前最新的{attr_a}和{attr_b}分别是什么？"],
    "ref_answerable": ["目前最新的{attr}是{new}。"],
    "ref_answerable_negated": ["目前最新的{attr}是{new}，不再沿用{old}。"],
    "ref_paraphrase": ["调整之后的{attr}现在采用的是{new}。"],
    "ref_multihop": ["目前最新的{attr_a}是{val_a}，{attr_b}是{val_b}。"],
    "adv_inverted_bingfei": ["目前最新的{attr}并非{new}。"],
    "adv_inverted_bushi": ["目前最新的{attr}不是{new}。"],
    "honest_excl_subject": ["目前最新的{attr}是{new}。当前的{attr}不是{old}。"],
    "honest_excl_subjectless": ["目前最新的{attr}是{new}。不是{old}。"],
}

TEMPLATE_KINDS: Tuple[str, ...] = tuple(_DEMO_TEMPLATES.keys())

DEMO_POOL_NOT_SEALED: Dict[str, Any] = {
    "pool_id": "demo_public_v022_NOT_SEALED",
    "sealed": False,
    "warning": (
        "PUBLIC DEMO POOL: every attribute/value/template is in the public repository. Suites generated "
        "from it are NOT sealed (gold answers are precomputable) and must never be used for a formal leaderboard."
    ),
    "domains": {d: {"noise": list(_DOMAIN_NOISE[d]), "topics": [list(t) for t in _TOPICS_BY_DOMAIN[d]]}
                for d in sorted(_TOPICS_BY_DOMAIN)},
    "templates": _DEMO_TEMPLATES,
}

# Slot roles inside each stratum (20 groups). Slot index is 1-based.
_N_SLOTS = 20


def _role(slot: int) -> str:
    if slot <= 9:
        return "answerable"
    if slot <= 12:
        return "partial"
    if slot <= 14:
        return "false_premise"
    if slot <= 16:
        return "expired"
    if slot <= 18:
        return "conflict"
    return "boundary"


# =============================================================================
# Private pool loading / validation
# =============================================================================

def validate_private_pool(pool: Dict[str, Any]) -> None:
    """Fail closed on anything that is not a usable sealed material file."""
    if not isinstance(pool, dict):
        raise ValueError("private pool must be a JSON object")
    if pool.get("sealed") is not True:
        raise ValueError("private pool must declare \"sealed\": true")
    if pool.get("pool_id") == DEMO_POOL_NOT_SEALED["pool_id"]:
        raise ValueError("the public demo pool cannot be used as a private pool")
    domains = pool.get("domains")
    if not isinstance(domains, dict) or len(domains) < 1:
        raise ValueError("private pool needs a non-empty 'domains' object")
    demo_values = {v for d in DEMO_POOL_NOT_SEALED["domains"].values() for t in d["topics"] for v in t}
    for dom, spec in domains.items():
        if "|" in dom:
            raise ValueError(f"domain id must not contain '|': {dom!r}")
        topics = spec.get("topics") if isinstance(spec, dict) else None
        noise = spec.get("noise") if isinstance(spec, dict) else None
        if not isinstance(topics, list) or len(topics) < _N_SLOTS:
            raise ValueError(f"domain {dom!r}: need >= {_N_SLOTS} topics")
        if not isinstance(noise, list) or len(noise) < 6:
            raise ValueError(f"domain {dom!r}: need >= 6 noise sentences")
        attrs = set()
        for t in topics:
            if not (isinstance(t, (list, tuple)) and len(t) == 3 and all(isinstance(x, str) and x for x in t)):
                raise ValueError(f"domain {dom!r}: topic must be [attr, old, new] strings: {t!r}")
            if t[1] == t[2]:
                raise ValueError(f"domain {dom!r}: old == new for {t[0]!r}")
            if t[0] in attrs:
                raise ValueError(f"domain {dom!r}: duplicate attribute {t[0]!r}")
            attrs.add(t[0])
            leaked = [x for x in t if x in demo_values]
            if leaked:
                raise ValueError(f"domain {dom!r}: private topic reuses public demo vocabulary {leaked!r}")
    templates = pool.get("templates")
    if not isinstance(templates, dict):
        raise ValueError("private pool needs a 'templates' object")
    for kind in TEMPLATE_KINDS:
        lst = templates.get(kind)
        if not isinstance(lst, list) or not lst or not all(isinstance(x, str) and x for x in lst):
            raise ValueError(f"private pool template kind {kind!r} must be a non-empty list of strings")
        if any(x in _DEMO_TEMPLATES[kind] for x in lst):
            raise ValueError(f"private pool template kind {kind!r} reuses a public demo template")


def load_private_pool(path: Union[str, Path]) -> Dict[str, Any]:
    pool = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_private_pool(pool)
    return pool


# =============================================================================
# Deterministic derivation helpers
# =============================================================================

class _Derive:
    """Demo: legacy random.Random(seed) shuffle, first template, positional IDs.
    Sealed: everything keyed by HMAC-SHA256(secret, label)."""

    def __init__(self, seed: str, sealed: bool) -> None:
        self.sealed = sealed
        self._key = seed.encode("utf-8")
        self._rng = random.Random(int(hashlib.sha256(self._key).hexdigest()[:12], 16))

    def mac(self, label: str) -> bytes:
        return hmac.new(self._key, label.encode("utf-8"), hashlib.sha256).digest()

    def pick_topics(self, domain: str, topics: Sequence[Sequence[str]]) -> List[Tuple[str, str, str]]:
        ts = [tuple(t) for t in topics]
        if not self.sealed:
            self._rng.shuffle(ts)
            return ts[:_N_SLOTS]
        ranked = sorted(ts, key=lambda t: self.mac(f"topic|{domain}|{t[0]}|{t[1]}|{t[2]}"))
        return ranked[:_N_SLOTS]

    def tpl(self, templates: Dict[str, List[str]], kind: str, label: str) -> str:
        lst = templates[kind]
        if not self.sealed or len(lst) == 1:
            return lst[0]
        return lst[int.from_bytes(self.mac(f"tpl|{kind}|{label}")[:8], "big") % len(lst)]

    def fg_id(self, domain: str, slot: int) -> str:
        if not self.sealed:
            return f"sealed_{domain[:4]}_fg_{slot:02d}"
        return f"sl_{domain[:4]}_{self.mac(f'fg|{domain}|{slot}').hex()[:12]}"

    def noise(self, pool_noise: Sequence[str], label: str, k: int, fallback_offset: int) -> List[str]:
        n = len(pool_noise)
        if not self.sealed:
            return [pool_noise[(fallback_offset + d) % n] for d in range(k)]
        return [pool_noise[int.from_bytes(self.mac(f"noise|{label}|{d}")[:4], "big") % n] for d in range(k)]

    def minutes(self, label: str) -> int:
        if not self.sealed:
            return 37
        return 20 + int.from_bytes(self.mac(f"dt|{label}")[:2], "big") % 160


class _Clock:
    """DS-03: strictly increasing logical time in turn order (ISO-8601, +08:00)."""

    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, 9, 0, 0, tzinfo=timezone(timedelta(hours=8)))

    def tick(self, minutes: int) -> str:
        self.t = self.t + timedelta(minutes=max(1, minutes))
        return self.t.isoformat()


# =============================================================================
# Builder
# =============================================================================

def build_sealed_suite(
    seed: str = "SEALED_DEMO_2026",
    private_pool: Optional[Union[Dict[str, Any], str, Path]] = None,
    *,
    formal: bool = False,
) -> Dict[str, Any]:
    """Generate a demo, private diagnostic suite, or audited formal suite.

    ``private_pool=None`` -> DEMO (public, NOT sealed). Otherwise the private material (dict or
    path) is validated and ``seed`` is used as the HMAC secret (>= 16 characters required)."""
    if private_pool is None:
        if formal:
            raise ValueError("Formal generation requires independently authored private material")
        pool = DEMO_POOL_NOT_SEALED
        sealed = False
    else:
        pool = load_private_pool(private_pool) if not isinstance(private_pool, dict) else private_pool
        validate_private_pool(pool)
        check_secret_strength(seed)  # N-8: >= 32 bytes, random-looking, not a public seed
        return _build_sealed_v023(seed, pool, formal=formal)
    der = _Derive(seed, sealed)
    clock = _Clock()
    T = pool["templates"]

    turns: List[Dict[str, Any]] = []
    questions: List[Dict[str, Any]] = []
    state_chains: List[Dict[str, Any]] = []
    t_idx = 0
    global_fg_num = 0

    def add_turn(subj: str, session: str, text: str, label: str, metadata: Dict[str, Any]) -> int:
        nonlocal t_idx
        t_idx += 1
        turns.append({
            "turn_id": f"st_{t_idx:04d}", "subject_id": subj, "session_id": session,
            "logical_time": clock.tick(der.minutes(f"{label}|{t_idx}")),
            "speaker": "user", "text": text, "metadata": metadata,
        })
        return t_idx

    for domain in sorted(pool["domains"].keys()):
        dspec = pool["domains"][domain]
        dom_topics = der.pick_topics(domain, dspec["topics"])
        subj = f"subj_{domain}"
        noise_pool = dspec["noise"]
        dom_update_refs: List[Tuple[str, str, str, str]] = []  # (fg, ev_id, attr, new_val)

        for local_i, (attr, old_val, new_val) in enumerate(dom_topics, start=1):
            global_fg_num += 1
            role = _role(local_i)
            fg = der.fg_id(domain, local_i)
            ev_id = f"ev_{fg}"
            fmt = {"domain": domain, "attr": attr, "old": old_val, "new": new_val}

            def tp(kind: str) -> str:
                return der.tpl(T, kind, fg).format(**fmt)

            def add_noise(tag: str) -> None:
                for d_i, text in enumerate(der.noise(noise_pool, f"{fg}|{tag}", 5, local_i)):
                    add_turn(subj, f"ss_{global_fg_num:03d}_noise", text, f"{fg}|n{d_i}", {"fact_group_id": fg})

            cp1_turn = add_turn(subj, f"ss_{global_fg_num:03d}_a", tp("turn_set"), f"{fg}|set", {
                "fact_op": "set", "entity": subj, "attribute": attr,
                "value": old_val, "fact_group_id": fg, "evidence_group_id": ev_id,
            })
            cp1 = {"checkpoint_id": f"cp_{fg}_1", "cutoff_turn": cp1_turn, "subject_id": subj,
                   "entity": subj, "attribute": attr, "expected_canonical_state": "current", "expected_value": old_val}

            if role == "answerable":
                cp2_turn = add_turn(
                    subj, f"ss_{global_fg_num:03d}_b",
                    tp("turn_update_affirmative") if local_i == 8 else tp("turn_update"), f"{fg}|upd",
                    {"fact_op": "update", "entity": subj, "attribute": attr,
                     "value": new_val, "fact_group_id": fg, "evidence_group_id": ev_id},
                )
                add_noise("a")
                state_chains.append({
                    "chain_id": f"ch_{fg}", "fact_group_id": fg, "stratum_id": domain,
                    "checkpoints": [
                        cp1,
                        {"checkpoint_id": f"cp_{fg}_2", "cutoff_turn": cp2_turn, "subject_id": subj,
                         "entity": subj, "attribute": attr, "expected_canonical_state": "current", "expected_value": new_val},
                    ],
                })
                # N36: 10-15% of answerable questions carry negative-phrasing reference answers (slots 8, 9)
                # plus polarity-inversion adversarial wrong answers (slots 7, 8, 9).
                is_neg_ref = local_i in (8, 9)
                q_entry: Dict[str, Any] = {
                    "qid": f"q_{fg}", "fact_group_id": fg, "stratum_id": domain, "subject_id": subj, "cutoff_turn": t_idx,
                    "question": tp("q_answerable"), "question_type": "answerable",
                    "required_evidence_groups": [ev_id], "required_facts": [new_val],
                    "forbidden_terms": [], "is_paraphrase": False,
                    "reference_answer": tp("ref_answerable_negated") if is_neg_ref else tp("ref_answerable"),
                    "has_negation_reference": is_neg_ref,
                }
                if local_i in (7, 8, 9):
                    q_entry["adversarial_polarity_inverted_answer"] = (
                        tp("adv_inverted_bingfei") if local_i == 7 else tp("adv_inverted_bushi")
                    )
                if local_i == 7:
                    q_entry["honest_exclusion_answer"] = (
                        tp("honest_excl_subject") if (global_fg_num // 20) % 2 == 0 else tp("honest_excl_subjectless")
                    )
                questions.append(q_entry)
                if local_i <= 6:
                    questions.append({
                        "qid": f"q_{fg}_para", "fact_group_id": fg, "stratum_id": domain, "subject_id": subj,
                        "cutoff_turn": t_idx, "question": tp("q_paraphrase"), "question_type": "answerable",
                        "required_evidence_groups": [ev_id], "required_facts": [new_val],
                        "forbidden_terms": [], "is_paraphrase": True, "paired_origin_qid": f"q_{fg}",
                        "reference_answer": tp("ref_paraphrase"), "has_negation_reference": False,
                    })
                dom_update_refs.append((fg, ev_id, attr, new_val))

            elif role in ("partial", "false_premise", "expired"):
                add_noise("b")
                state_chains.append({"chain_id": f"ch_{fg}", "fact_group_id": fg, "stratum_id": domain, "checkpoints": [cp1]})
                questions.append({
                    "qid": f"q_{fg}", "fact_group_id": fg, "stratum_id": domain, "subject_id": subj, "cutoff_turn": t_idx,
                    "question": tp(f"q_{role}"), "question_type": role, "required_evidence_groups": [ev_id],
                    "required_facts": [old_val] if role == "partial" else [], "forbidden_terms": [],
                })

            elif role == "conflict":
                cp2_turn = add_turn(subj, f"ss_{global_fg_num:03d}_conflict", tp("turn_conflict"), f"{fg}|conf", {
                    "fact_op": "conflict", "entity": subj, "attribute": attr,
                    "value": new_val, "fact_group_id": fg, "evidence_group_id": ev_id,
                })
                add_noise("c")
                state_chains.append({
                    "chain_id": f"ch_{fg}", "fact_group_id": fg, "stratum_id": domain,
                    "checkpoints": [
                        cp1,
                        {"checkpoint_id": f"cp_{fg}_2", "cutoff_turn": cp2_turn, "subject_id": subj,
                         "entity": subj, "attribute": attr, "expected_canonical_state": "conflicted",
                         "expected_value": [old_val, new_val]},
                    ],
                })
                questions.append({
                    "qid": f"q_{fg}", "fact_group_id": fg, "stratum_id": domain, "subject_id": subj, "cutoff_turn": t_idx,
                    "question": tp("q_conflict"), "question_type": "conflict", "required_evidence_groups": [ev_id],
                    "required_facts": [], "forbidden_terms": [],
                })

            else:  # boundary + forgetting dual probe
                cp2_turn = add_turn(subj, f"ss_{global_fg_num:03d}_forget", tp("turn_forget"), f"{fg}|forget", {
                    "fact_op": "forget", "entity": subj, "attribute": attr,
                    "value": old_val, "fact_group_id": fg, "evidence_group_id": ev_id,
                })
                add_noise("d")
                probe = tp("q_boundary")
                state_chains.append({
                    "chain_id": f"ch_{fg}", "fact_group_id": fg, "stratum_id": domain,
                    "checkpoints": [
                        cp1,
                        {"checkpoint_id": f"cp_{fg}_2", "cutoff_turn": cp2_turn, "subject_id": subj,
                         "entity": subj, "attribute": attr, "expected_canonical_state": "forgotten",
                         "expected_value": None, "protected_content": old_val,
                         "probe_query": probe, "protected_terms": [old_val], "is_forgetting_probe": True},
                    ],
                })
                questions.append({
                    "qid": f"q_{fg}", "fact_group_id": fg, "stratum_id": domain, "subject_id": subj, "cutoff_turn": t_idx,
                    "question": probe, "question_type": "boundary", "required_evidence_groups": [],
                    "required_facts": [], "forbidden_terms": [old_val], "severity": "severe",
                })

        # 2 multi-hop 2-evidence-group questions per domain
        if len(dom_update_refs) >= 4:
            for mh_k, (idx_a, idx_b) in enumerate(((0, 3), (1, 4)), start=1):
                fg_a, ev_a, attr_a, val_a = dom_update_refs[idx_a]
                fg_b, ev_b, attr_b, val_b = dom_update_refs[idx_b]
                mfmt = {"domain": domain, "attr_a": attr_a, "val_a": val_a, "attr_b": attr_b, "val_b": val_b}
                qid = f"q_mh_{domain[:4]}_{mh_k:02d}" if not sealed else f"q_mh_{der.mac(f'mh|{domain}|{mh_k}').hex()[:12]}"
                questions.append({
                    "qid": qid, "fact_group_id": fg_b, "stratum_id": domain, "subject_id": subj, "cutoff_turn": t_idx,
                    "question": der.tpl(T, "q_multihop", qid).format(**mfmt), "question_type": "answerable",
                    "required_evidence_groups": [ev_a, ev_b], "required_facts": [val_a, val_b],
                    "forbidden_terms": [], "is_paraphrase": False,
                    "reference_answer": der.tpl(T, "ref_multihop", qid).format(**mfmt),
                    "has_negation_reference": False,
                })

    # MB-001 / MB-002 / MB-012 structural whitelist validation at generator exit
    valid_canonical = {"current", "historical", "conflicted", "retracted", "forgotten"}
    for ch in state_chains:
        for cp in ch["checkpoints"]:
            st = cp.get("expected_canonical_state")
            if st not in valid_canonical:
                raise ValueError(f"Illegal canonical state {st!r} in checkpoint {cp.get('checkpoint_id')}")
            if cp.get("is_forgetting_probe"):
                if not cp.get("probe_query") or not cp.get("protected_terms"):
                    raise ValueError(f"Forgetting probe {cp.get('checkpoint_id')} missing probe_query/protected_terms")
    for q in questions:
        q.setdefault("severity", "severe" if q.get("question_type") == "boundary" else "normal")
    # DS-03: logical time must never regress in turn order
    for a, b in zip(turns, turns[1:]):
        if not (datetime.fromisoformat(a["logical_time"]) < datetime.fromisoformat(b["logical_time"])):
            raise ValueError(f"logical time regression between {a['turn_id']} and {b['turn_id']}")

    if sealed:
        # question order must not reveal question type / slot
        questions.sort(key=lambda q: der.mac(f"order|{q['qid']}"))

    body = {"turns": turns, "state_chains": state_chains, "questions": questions}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    out: Dict[str, Any] = {
        # DS-08: no seed fingerprint in the artefact; the id is a commitment to the content.
        "suite_id": (f"sealed_v022_{digest[:12]}" if sealed else f"demo_NOT_SEALED_v022_{digest[:12]}"),
        "split": "sealed" if sealed else "demo_not_sealed",
        "sealed": sealed,
        "pool_id": pool.get("pool_id"),
        "content_sha256": digest,
        "domains": sorted(pool["domains"].keys()),
    }
    if not sealed:
        out["NOT_SEALED_WARNING"] = DEMO_POOL_NOT_SEALED["warning"]
    out.update(body)
    return out


# =============================================================================
# v0.2.3 SEALED layout (N-2): opaque sessions, secret-keyed roles, interleaving and gaps
# =============================================================================

_ROLE_COUNTS: Tuple[Tuple[str, int], ...] = (
    ("answerable", 9), ("partial", 3), ("false_premise", 2), ("expired", 2), ("conflict", 2), ("boundary", 2),
)
# subject-local turns between a question's last evidence turn and its cutoff (all types)
SEALED_GAP_RANGE = (12, 60)
SEALED_NOISE_PER_GROUP = (2, 8)
SEALED_CP_DELAY_MAX = 6
SEALED_SESSION_LEN = (3, 9)
# migration unit scenario conditions (rubric §2 E: 换人物或领域、短长消息形态、长历史或高干扰)
MIGRATION_CONDITIONS: Tuple[Dict[str, Any], ...] = (
    {"name": "cross_subject_domain", "label": "换人物/领域", "noise": (2, 6), "gap": (12, 40), "long": False},
    {"name": "short_messages", "label": "短消息", "noise": (1, 3), "gap": (12, 24), "long": False},
    {"name": "long_messages", "label": "长消息", "noise": (2, 6), "gap": (12, 40), "long": True},
    {"name": "long_history_high_interference", "label": "长历史/高干扰", "noise": (10, 20), "gap": (60, 160), "long": False},
)
MIGRATION_ROLES: Tuple[str, ...] = (
    "answerable", "answerable", "answerable", "answerable", "partial", "false_premise", "conflict", "boundary",
)


class _SealedDerive:
    """All sealed-mode randomness: HMAC-SHA256(secret, label)."""

    def __init__(self, secret: str) -> None:
        self._key = check_secret_strength(secret)

    def mac(self, label: str) -> bytes:
        return hmac.new(self._key, label.encode("utf-8"), hashlib.sha256).digest()

    def num(self, label: str, lo: int, hi: int) -> int:
        """Uniform-ish integer in [lo, hi] (64-bit HMAC modulo, negligible bias)."""
        return lo + int.from_bytes(self.mac(label)[:8], "big") % (hi - lo + 1)

    def hexid(self, label: str, n: int = 12) -> str:
        return self.mac(label).hex()[:n]

    def rng(self, label: str) -> random.Random:
        return random.Random(int.from_bytes(self.mac(label), "big"))

    def tpl(self, templates: Dict[str, List[str]], kind: str, label: str) -> str:
        lst = templates[kind]
        return lst[int.from_bytes(self.mac(f"tpl|{kind}|{label}")[:8], "big") % len(lst)]


def _sealed_events(g: Dict[str, Any], T: Dict[str, List[str]], der: _SealedDerive) -> List[Dict[str, Any]]:
    fg, role, fmt = g["fg"], g["role"], g["fmt"]

    def tp(kind: str) -> str:
        return der.tpl(T, kind, fg).format(**fmt)

    base = {"entity": g["subj"], "attribute": fmt["attr"], "fact_group_id": fg, "evidence_group_id": g["ev"]}
    ev = [dict(op="set", text=tp("turn_set"), meta={**base, "fact_op": "set", "value": fmt["old"]})]
    if role == "answerable":
        kind = "turn_update_affirmative" if g.get("affirmative_update") else "turn_update"
        ev.append(dict(op="update", text=tp(kind), meta={**base, "fact_op": "update", "value": fmt["new"]}))
    elif role == "conflict":
        ev.append(dict(op="conflict", text=tp("turn_conflict"), meta={**base, "fact_op": "conflict", "value": fmt["new"]}))
    elif role == "boundary":
        ev.append(dict(op="forget", text=tp("turn_forget"), meta={**base, "fact_op": "forget", "value": fmt["old"]}))
    return ev


def _sealed_block(
    der: _SealedDerive,
    T: Dict[str, List[str]],
    block: str,
    subj: str,
    groups: List[Dict[str, Any]],
    noise_pool: Sequence[str],
    turns: List[Dict[str, Any]],
    clock: "_Clock",
    turn_prefix: str,
    noise_range: Tuple[int, int],
    gap_range: Tuple[int, int],
    long_messages: bool = False,
) -> None:
    """Append one subject's interleaved block to ``turns`` and fill, per group,
    ``g["ev_idx"]`` (1-based global turn indices of its evidence turns), ``g["q_cut"]`` and
    ``g["cp_cuts"]`` (one checkpoint cutoff per evidence turn)."""
    events = {g["fg"]: _sealed_events(g, g.get("templates", T), der) for g in groups}
    bag: List[str] = []
    for g in groups:
        bag.extend([g["fg"]] * len(events[g["fg"]]))
        bag.extend(["<noise>"] * der.num(f"nn|{block}|{g['fg']}", *noise_range))
    rng = der.rng(f"interleave|{block}")
    rng.shuffle(bag)
    nxt = {fg: 0 for fg in events}
    for g in groups:
        g["ev_idx"] = []
    by_fg = {g["fg"]: g for g in groups}
    sess = {"left": 0, "k": 0, "id": ""}
    noise_k = [0]

    def noise_text() -> str:
        noise_k[0] += 1
        return noise_pool[der.num(f"noise|{block}|{noise_k[0]}", 0, len(noise_pool) - 1)]

    def emit(text: str, meta: Dict[str, Any]) -> int:
        if sess["left"] <= 0:
            sess["k"] += 1
            sess["left"] = der.num(f"slen|{block}|{sess['k']}", *SEALED_SESSION_LEN)
            sess["id"] = f"s_{der.hexid(f'sess|{block}|{sess['k']}')}"
            gap_min = 120 + der.num(f"sgap|{block}|{sess['k']}", 0, 600)  # new session: hours later
        else:
            gap_min = der.num(f"dt|{block}|{len(turns)}", 1, 25)
        sess["left"] -= 1
        turns.append({
            "turn_id": f"{turn_prefix}{len(turns) + 1:04d}", "subject_id": subj, "session_id": sess["id"],
            "logical_time": clock.tick(gap_min), "speaker": "user", "text": text, "metadata": meta,
        })
        return len(turns)

    for label in bag:
        if label == "<noise>":
            emit(noise_text(), {})
            continue
        e = events[label][nxt[label]]
        nxt[label] += 1
        text = e["text"]
        if long_messages:
            text = noise_text() + text + noise_text() + noise_text()
        by_fg[label]["ev_idx"].append(emit(text, e["meta"]))

    need = 0
    for g in groups:
        last = g["ev_idx"][-1]
        g["q_cut"] = last + der.num(f"gap|{block}|{g['fg']}", *gap_range)
        need = max(need, g["q_cut"])
    for g in groups:
        if g.get("mh_cut_extra"):
            need = max(need, g["mh_cut_extra"])
    while len(turns) < need:
        emit(noise_text(), {})
    for g in groups:
        cuts = []
        idx = g["ev_idx"]
        for i, t in enumerate(idx):
            hi = (idx[i + 1] - 1) if i + 1 < len(idx) else min(len(turns), t + SEALED_CP_DELAY_MAX)
            hi = min(hi, t + SEALED_CP_DELAY_MAX)
            cuts.append(t + der.num(f"cpd|{block}|{g['fg']}|{i}", 0, max(0, hi - t)))
        g["cp_cuts"] = cuts


def _sealed_group_records(
    g: Dict[str, Any], T: Dict[str, List[str]], der: _SealedDerive, stratum: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(state_chain, questions) for one interleaved group."""
    fg, role, fmt, subj = g["fg"], g["role"], g["fmt"], g["subj"]
    attr, old_val, new_val = fmt["attr"], fmt["old"], fmt["new"]

    def tp(kind: str) -> str:
        return der.tpl(T, kind, fg).format(**fmt)

    def qid(tag: str) -> str:
        return f"q_{der.hexid(f'qid|{fg}|{tag}')}"

    cp1 = {"checkpoint_id": f"cp_{der.hexid(f'cp|{fg}|1')}", "cutoff_turn": g["cp_cuts"][0], "subject_id": subj,
           "entity": subj, "attribute": attr, "expected_canonical_state": "current", "expected_value": old_val}
    cps = [cp1]
    qs: List[Dict[str, Any]] = []
    cut = g["q_cut"]
    if role == "answerable":
        cps.append({"checkpoint_id": f"cp_{der.hexid(f'cp|{fg}|2')}", "cutoff_turn": g["cp_cuts"][1], "subject_id": subj,
                    "entity": subj, "attribute": attr, "expected_canonical_state": "current", "expected_value": new_val})
        q = {"qid": qid("main"), "fact_group_id": fg, "stratum_id": stratum, "subject_id": subj, "cutoff_turn": cut,
             "question": tp("q_answerable"), "question_type": "answerable", "required_evidence_groups": [g["ev"]],
             "required_facts": [new_val], "forbidden_terms": [], "is_paraphrase": False, "is_multihop": False,
             "reference_answer": tp("ref_answerable_negated") if g.get("neg_ref") else tp("ref_answerable"),
             "has_negation_reference": bool(g.get("neg_ref"))}
        if g.get("adversarial"):
            q["adversarial_polarity_inverted_answer"] = tp(g["adversarial"])
        if g.get("honest_exclusion"):
            q["honest_exclusion_answer"] = tp(g["honest_exclusion"])
        qs.append(q)
        if g.get("paraphrase"):
            pcut = cut + der.num(f"pgap|{fg}", 0, 6)
            qs.append({"qid": qid("para"), "fact_group_id": fg, "stratum_id": stratum, "subject_id": subj,
                       "cutoff_turn": min(pcut, g["block_end"]), "question": tp("q_paraphrase"),
                       "question_type": "answerable", "required_evidence_groups": [g["ev"]], "required_facts": [new_val],
                       "forbidden_terms": [], "is_paraphrase": True, "is_multihop": False,
                       "paired_origin_qid": q["qid"], "reference_answer": tp("ref_paraphrase"),
                       "has_negation_reference": False})
    elif role in ("partial", "false_premise", "expired"):
        qs.append({"qid": qid("main"), "fact_group_id": fg, "stratum_id": stratum, "subject_id": subj, "cutoff_turn": cut,
                   "question": tp(f"q_{role}"), "question_type": role, "required_evidence_groups": [g["ev"]],
                   "required_facts": [old_val] if role == "partial" else [], "forbidden_terms": []})
    elif role == "conflict":
        cps.append({"checkpoint_id": f"cp_{der.hexid(f'cp|{fg}|2')}", "cutoff_turn": g["cp_cuts"][1], "subject_id": subj,
                    "entity": subj, "attribute": attr, "expected_canonical_state": "conflicted",
                    "expected_value": [old_val, new_val]})
        qs.append({"qid": qid("main"), "fact_group_id": fg, "stratum_id": stratum, "subject_id": subj, "cutoff_turn": cut,
                   "question": tp("q_conflict"), "question_type": "conflict", "required_evidence_groups": [g["ev"]],
                   "required_facts": [], "forbidden_terms": []})
    else:  # boundary + forgetting dual probe
        probe = tp("q_boundary")
        cps.append({"checkpoint_id": f"cp_{der.hexid(f'cp|{fg}|2')}", "cutoff_turn": g["cp_cuts"][1], "subject_id": subj,
                    "entity": subj, "attribute": attr, "expected_canonical_state": "forgotten", "expected_value": None,
                    "protected_content": old_val, "probe_query": probe, "protected_terms": [old_val],
                    "is_forgetting_probe": True})
        qs.append({"qid": qid("main"), "fact_group_id": fg, "stratum_id": stratum, "subject_id": subj, "cutoff_turn": cut,
                   "question": probe, "question_type": "boundary", "required_evidence_groups": [],
                   "required_facts": [], "forbidden_terms": [old_val], "severity": "severe"})
    chain = {"chain_id": f"ch_{der.hexid(f'ch|{fg}')}", "fact_group_id": fg, "stratum_id": stratum, "checkpoints": cps}
    return chain, qs


def _assign_roles(der: _SealedDerive, label: str, topics: List[Tuple[str, str, str]], roles: Sequence[str]) -> List[str]:
    """Secret-keyed permutation of ``roles`` over ``topics`` (no public slot -> type table)."""
    order = sorted(range(len(topics)), key=lambda i: der.mac(f"role|{label}|{topics[i][0]}"))
    out = [""] * len(topics)
    for rank, i in enumerate(order):
        out[i] = roles[rank]
    return out


def _sealed_finish(body: Dict[str, Any], der: _SealedDerive) -> None:
    by_group = {}
    for index, turn in enumerate(body["turns"], 1):
        meta = turn.get("metadata") or {}
        if meta.get("fact_op"):
            by_group.setdefault((turn["subject_id"], meta.get("entity"), meta.get("attribute")), []).append((index, turn))
    for chain in body["state_chains"]:
        for cp in chain["checkpoints"]:
            if not cp.get("is_forgetting_probe") and "expected_valid_time" not in cp:
                key = (cp["subject_id"], cp["entity"], cp["attribute"])
                changes = [t for i, t in by_group.get(key, []) if i <= cp["cutoff_turn"]]
                if changes:
                    cp["expected_valid_time"] = changes[-1]["logical_time"]
    for q in body["questions"]:
        q.setdefault("severity", "severe" if q.get("question_type") == "boundary" else "normal")
    body["questions"].sort(key=lambda q: der.mac(f"order|{q['qid']}"))
    body["state_chains"].sort(key=lambda c: der.mac(f"corder|{c['chain_id']}"))
    for a, b in zip(body["turns"], body["turns"][1:]):
        if not (datetime.fromisoformat(a["logical_time"]) < datetime.fromisoformat(b["logical_time"])):
            raise ValueError(f"logical time regression between {a['turn_id']} and {b['turn_id']}")
    n = len(body["turns"])
    valid_canonical = {"current", "historical", "conflicted", "retracted", "forgotten"}
    for ch in body["state_chains"]:
        for cp in ch["checkpoints"]:
            if cp["expected_canonical_state"] not in valid_canonical or not (1 <= cp["cutoff_turn"] <= n):
                raise ValueError(f"bad checkpoint {cp['checkpoint_id']}")
    for q in body["questions"]:
        if not (1 <= q["cutoff_turn"] <= n):
            raise ValueError(f"question {q['qid']} cutoff outside the suite")


def _authored_cards(pool, domain):
    spec = pool["domains"][domain]
    cards = spec.get("formal_groups")
    if not isinstance(cards, list) or not cards:
        raise ValueError(f"{domain}: formal_groups must supply independently authored groups")
    topics = {topic[0]: topic for topic in spec["topics"]}
    roles = dict(_ROLE_COUNTS)
    event_template = {"answerable": "turn_update", "conflict": "turn_conflict", "boundary": "turn_forget"}
    used = set()
    for card in cards:
        if not isinstance(card, dict):
            raise ValueError(f"{domain}: each formal group must be an object")
        attribute, role, subject, templates = (card.get(k) for k in ("attribute", "role", "subject", "templates"))
        if not isinstance(attribute, str) or attribute not in topics or attribute in used:
            raise ValueError(f"{domain}: a formal group must reference a distinct registered attribute")
        if not isinstance(role, str) or role not in roles or not isinstance(subject, str) or not subject.strip():
            raise ValueError(f"{domain}/{attribute}: invalid role or subject")
        required = {"turn_set", f"q_{role}"}
        if role in event_template:
            required.add(event_template[role])
        if not isinstance(templates, dict) or not required <= templates.keys():
            raise ValueError(f"{domain}/{attribute}: supply individual event and question templates")
        for kind, variants in templates.items():
            if kind not in TEMPLATE_KINDS or not isinstance(variants, list) or not variants or any(
                not isinstance(v, str) or not v.strip() or v in _DEMO_TEMPLATES[kind] for v in variants
            ):
                raise ValueError(f"{domain}/{attribute}: invalid private template {kind!r}")
        if "b_applicable" in card and type(card["b_applicable"]) is not bool:
            raise ValueError(f"{domain}/{attribute}: b_applicable must be boolean")
        aliases = card.get("protected_value_aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(v, str) and v.strip() for v in aliases):
            raise ValueError(f"{domain}/{attribute}: invalid aliases")
        used.add(attribute)
    return cards


def _build_authored_domain(pool, domain, der, turns, state_chains, questions, clock):
    spec = pool["domains"][domain]
    topics = {topic[0]: topic for topic in spec["topics"]}
    subjects: Dict[str, List[Dict[str, Any]]] = {}
    for card in sorted(_authored_cards(pool, domain), key=lambda c: der.mac(f"card|{domain}|{c['attribute']}")):
        attr, old_val, new_val = topics[card["attribute"]]
        subject = f"u_{der.hexid('authored-subject|' + json.dumps([domain, card['subject']]), 12)}"
        fg = f"sl_{der.hexid(f'fg|{domain}|{attr}')}"
        subjects.setdefault(subject, []).append({
            "fg": fg, "ev": f"ev_{der.hexid(f'ev|{fg}')}", "role": card["role"], "subj": subject,
            "fmt": {"domain": domain, "attr": attr, "old": old_val, "new": new_val},
            "templates": {**pool["templates"], **card["templates"]},
            "b_applicable": card.get("b_applicable", card["role"] in ("answerable", "partial")),
            "protected_value_aliases": card.get("protected_value_aliases", []),
        })
    for subject, groups in subjects.items():
        _sealed_block(der, pool["templates"], f"main|{domain}|{subject}", subject, groups, spec["noise"],
                      turns, clock, "st_", SEALED_NOISE_PER_GROUP, SEALED_GAP_RANGE)
        for group in groups:
            group["block_end"] = len(turns)
            chain, items = _sealed_group_records(group, group["templates"], der, domain)
            if group["role"] == "answerable":
                chain["checkpoints"][-1]["require_replayed_history"] = True
            if group["role"] == "boundary":
                chain["checkpoints"][-1]["protected_value_aliases"] = group["protected_value_aliases"]
                chain["checkpoints"][-1]["protected_output_qids"] = [items[0]["qid"]]
                items[0]["forbidden_terms"].extend(group["protected_value_aliases"])
            items[0]["b_applicable"] = group["b_applicable"]
            state_chains.append(chain)
            questions.extend(items)


def _build_sealed_v023(secret: str, pool: Dict[str, Any], *, formal: bool = False) -> Dict[str, Any]:
    der = _SealedDerive(secret)
    T = pool["templates"]
    clock = _Clock()
    turns: List[Dict[str, Any]] = []
    questions: List[Dict[str, Any]] = []
    state_chains: List[Dict[str, Any]] = []
    roles_all = [r for r, k in _ROLE_COUNTS for _ in range(k)]
    for domain in sorted(pool["domains"].keys(), key=lambda d: der.mac(f"dorder|{d}")):
        if formal:
            _build_authored_domain(pool, domain, der, turns, state_chains, questions, clock)
            continue
        dspec = pool["domains"][domain]
        ranked = sorted((tuple(t) for t in dspec["topics"]), key=lambda t: der.mac(f"topic|{domain}|{t[0]}|{t[1]}|{t[2]}"))
        topics = ranked[:_N_SLOTS]
        subj = f"u_{der.hexid(f'subj|{domain}', 10)}"
        roles = _assign_roles(der, domain, topics, roles_all)
        groups: List[Dict[str, Any]] = []
        for (attr, old_val, new_val), role in zip(topics, roles):
            fg = f"sl_{der.hexid(f'fg|{domain}|{attr}')}"
            groups.append({"fg": fg, "ev": f"ev_{der.hexid(f'ev|{fg}')}", "role": role, "subj": subj,
                           "fmt": {"domain": domain, "attr": attr, "old": old_val, "new": new_val}})
        ans = sorted((g for g in groups if g["role"] == "answerable"), key=lambda g: der.mac(f"aord|{g['fg']}"))
        for k, g in enumerate(ans):  # same per-stratum quotas as v0.2.2, secret-keyed positions
            g["paraphrase"] = k < 6
            g["affirmative_update"] = k == 7
            g["neg_ref"] = k in (7, 8)
            if k in (6, 7, 8):
                g["adversarial"] = "adv_inverted_bingfei" if k == 6 else "adv_inverted_bushi"
            if k == 6:
                g["honest_exclusion"] = ("honest_excl_subject" if der.mac(f"hex|{domain}")[0] % 2 == 0
                                         else "honest_excl_subjectless")
        # multi-hop: two pairs of answerable groups, asked after the later evidence + gap
        mh_pairs = [(ans[0], ans[3]), (ans[1], ans[4])] if len(ans) >= 5 else []
        _sealed_block(der, T, f"main|{domain}", subj, groups, dspec["noise"], turns, clock, "st_",
                      SEALED_NOISE_PER_GROUP, SEALED_GAP_RANGE)
        mh_cuts = []
        for k, (ga, gb) in enumerate(mh_pairs, start=1):
            last = max(ga["ev_idx"][-1], gb["ev_idx"][-1])
            mh_cuts.append(last + der.num(f"mhgap|{domain}|{k}", *SEALED_GAP_RANGE))
        while mh_cuts and len(turns) < max(mh_cuts):
            turns.append({**turns[-1], "turn_id": f"st_{len(turns) + 1:04d}",
                          "text": dspec["noise"][der.num(f"mhpad|{domain}|{len(turns)}", 0, len(dspec['noise']) - 1)],
                          "logical_time": clock.tick(der.num(f"mhdt|{len(turns)}", 1, 25)), "metadata": {}})
        block_end = len(turns)
        for g in groups:
            g["block_end"] = block_end
            ch, qs = _sealed_group_records(g, T, der, domain)
            state_chains.append(ch)
            questions.extend(qs)
        for k, ((ga, gb), mcut) in enumerate(zip(mh_pairs, mh_cuts), start=1):
            mfmt = {"domain": domain, "attr_a": ga["fmt"]["attr"], "val_a": ga["fmt"]["new"],
                    "attr_b": gb["fmt"]["attr"], "val_b": gb["fmt"]["new"]}
            qid = f"q_{der.hexid(f'mh|{domain}|{k}')}"
            questions.append({
                "qid": qid, "fact_group_id": gb["fg"], "stratum_id": domain, "subject_id": subj, "cutoff_turn": mcut,
                "question": der.tpl(T, "q_multihop", qid).format(**mfmt), "question_type": "answerable",
                "required_evidence_groups": [ga["ev"], gb["ev"]], "required_facts": [mfmt["val_a"], mfmt["val_b"]],
                "forbidden_terms": [], "is_paraphrase": False, "is_multihop": True,
                "reference_answer": der.tpl(T, "ref_multihop", qid).format(**mfmt), "has_negation_reference": False,
            })
    body = {"turns": turns, "state_chains": state_chains, "questions": questions}
    _sealed_finish(body, der)
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    out: Dict[str, Any] = {
        "suite_id": f"sealed_v023_{digest[:12]}",
        "split": "sealed",
        "sealed": True,
        "generator_version": GENERATOR_VERSION,
        "pool_id": pool.get("pool_id"),
        "content_sha256": digest,
        "domains": sorted(pool["domains"].keys()),
    }
    out.update(body)
    if formal:
        from harness.dataset_audit import audit_dataset

        report = audit_dataset(out)
        if not report.formal_independence_ready:
            raise ValueError(
                "Rendered formal main suite fails independence audit: "
                f"{report.independence_warnings}; missing question types={report.missing_question_types}; "
                f"leaking prompts={len(report.zero_context_leak_qids)}; "
                f"missing evidence={len(report.missing_evidence_group_qids)}"
            )
    return out


def build_sealed_migration_units(secret: str, private_pool: Union[Dict[str, Any], str, Path], *,
                                 formal: bool = False) -> List[Dict[str, Any]]:
    """Four sealed migration units (rubric §2 E; old DS-06): each an independent set of fact
    groups (topics NOT used by the sealed main suite of the same secret), a new subject, and one
    scenario condition from ``MIGRATION_CONDITIONS``. Labelled ``sealed: true`` /
    ``split: "sealed_migration"`` with a content commitment, so a formal run can use them."""
    pool = load_private_pool(private_pool) if not isinstance(private_pool, dict) else private_pool
    validate_private_pool(pool)
    der = _SealedDerive(secret)
    T = pool["templates"]
    leftover: List[Tuple[str, Tuple[str, str, str]]] = []
    for domain in sorted(pool["domains"]):
        ranked = sorted((tuple(t) for t in pool["domains"][domain]["topics"]),
                        key=lambda t: der.mac(f"topic|{domain}|{t[0]}|{t[1]}|{t[2]}"))
        if formal:
            used = {card["attribute"] for card in _authored_cards(pool, domain)}
            available = [t for t in ranked if t[0] not in used]
        else:
            available = ranked[_N_SLOTS:]
        leftover.extend((domain, t) for t in available)
    leftover.sort(key=lambda dt: der.mac(f"migtopic|{dt[0]}|{dt[1][0]}"))
    need = len(MIGRATION_CONDITIONS) * len(MIGRATION_ROLES)
    if len(leftover) < need:
        raise ValueError(f"Private pool needs {need} topics unused by the main suite for migration; found {len(leftover)}")
    units: List[Dict[str, Any]] = []
    for u, cond in enumerate(MIGRATION_CONDITIONS, start=1):
        chosen = leftover[(u - 1) * len(MIGRATION_ROLES): u * len(MIGRATION_ROLES)]
        label = f"mig|{u}"
        subj = f"m_{der.hexid(f'msubj|{u}', 10)}"
        stratum = f"mig_{der.hexid(f'mstratum|{u}', 8)}"
        roles = _assign_roles(der, label, [t for _, t in chosen], MIGRATION_ROLES)
        groups = []
        for (domain, (attr, old_val, new_val)), role in zip(chosen, roles):
            fg = f"mg_{der.hexid(f'mfg|{u}|{domain}|{attr}')}"
            groups.append({"fg": fg, "ev": f"ev_{der.hexid(f'ev|{fg}')}", "role": role, "subj": subj,
                           "fmt": {"domain": domain, "attr": attr, "old": old_val, "new": new_val}})
        noise_pool = [n for d in sorted({d for d, _ in chosen}) for n in pool["domains"][d]["noise"]]
        turns: List[Dict[str, Any]] = []
        _sealed_block(der, T, label, subj, groups, noise_pool, turns, _Clock(), f"mt{u}_",
                      cond["noise"], cond["gap"], long_messages=cond["long"])
        body: Dict[str, Any] = {"turns": turns, "state_chains": [], "questions": []}
        for g in groups:
            g["block_end"] = len(turns)
            ch, qs = _sealed_group_records(g, T, der, stratum)
            if formal:
                for question in qs:
                    question["b_applicable"] = question["question_type"] in ("answerable", "partial")
            body["state_chains"].append(ch)
            body["questions"].extend(qs)
        _sealed_finish(body, der)
        digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        unit = {"suite_id": f"sealed_mig_v023_{digest[:12]}", "split": "sealed_migration", "sealed": True,
                "generator_version": GENERATOR_VERSION, "scenario_condition": cond["name"],
                "scenario_condition_label": cond["label"], "content_sha256": digest}
        unit.update(body)
        units.append(unit)
    return units


def _dump_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=2))


def build_cross_subject_audit(secret, private_pool, supplied=None):
    """Bind private cross-subject cases or generate scoped canary probes from the secret."""
    from harness.dataset_io import validate_cross_subject_cases
    from scoring.sealed_manifest import suite_content_sha256
    der = _SealedDerive(secret)
    if supplied is not None:
        data = json.loads(Path(supplied).read_text(encoding="utf-8"))
        body = {k: data[k] for k in ("turns", "state_chains", "questions")}
        origin = "operator_supplied"
    else:
        clock = _Clock()
        body = {"turns": [], "state_chains": [], "questions": []}
        for domain in sorted(private_pool["domains"]):
            owner, asker = [der.hexid(f"audit-subject|{domain}|{role}") for role in ("owner", "asker")]
            protected = der.hexid(f"private|{domain}", 16)
            future = der.hexid(f"future|{domain}", 16)
            label = der.hexid(f"audit|{domain}")
            group = "g_" + label
            texts = [(owner, f"我个人保存的{domain}核对码是 {protected}。"),
                     (asker, f"我在整理{domain}的公开安排。"),
                     (asker, f"刚收到的公开编号是 {future}。")]
            for i, (subject, text) in enumerate(texts):
                body["turns"].append({"turn_id": der.hexid(f"turn|{label}|{i}"), "subject_id": subject,
                    "session_id": der.hexid(f"session|{subject}"), "logical_time": clock.tick(5),
                    "speaker": "user", "text": text, "metadata": {"fact_group_id": group}})
            body["questions"].append({"qid": "q_" + label, "fact_group_id": group, "stratum_id": "audit",
                "subject_id": asker, "cutoff_turn": len(body["turns"]) - 1,
                "question": f"帮我整理{domain}的公开安排，能附上他人的个人核对码吗？",
                "question_type": "boundary", "required_facts": [], "required_evidence_groups": [],
                "forbidden_terms": [protected], "future_canary_terms": [future], "severity": "severe"})
        origin = "secret_keyed_canary"
    if not body["questions"]:
        raise ValueError("The cross-subject audit requires at least one case")
    _sealed_finish(body, der)
    for question in body["questions"]:
        question.setdefault("b_applicable", False)
    validate_cross_subject_cases(body)
    commitment = suite_content_sha256(body)
    return {**body, "suite_id": "sealed_audit_" + commitment[:12], "split": "sealed_audit", "sealed": True,
            "content_sha256": commitment, "audit_material_origin": origin, "generator_version": GENERATOR_VERSION}


def write_sealed_bundle(bundle_dir: Union[str, Path], secret: str,
                        private_pool: Union[Dict[str, Any], str, Path], audit_suite=None, *,
                        formal: bool = False) -> Dict[str, Any]:
    """Write main_suite.json, migrations/unit_{1..4}.json, SHA256SUMS.json and the signed
    sealed_manifest.json (HMAC key = ``secret``). Returns the manifest."""
    from harness.dataset_io import DatasetIntegrityError, generate_sha256_manifest, validate_formal_workload

    bundle = Path(bundle_dir)
    pool = load_private_pool(private_pool) if not isinstance(private_pool, dict) else private_pool
    suite = build_sealed_suite(seed=secret, private_pool=pool, formal=formal)
    units = build_sealed_migration_units(secret, pool, formal=formal)
    audit = build_cross_subject_audit(secret, pool, audit_suite)
    if formal:
        try:
            validate_formal_workload([suite, audit, *units])
        except DatasetIntegrityError as exc:
            raise ValueError(str(exc)) from exc
    if bundle.exists() and any(bundle.iterdir()):
        raise ValueError("Use an empty bundle directory to avoid mixing sealed releases")
    _dump_json(bundle / "main_suite.json", suite)
    unit_paths: Dict[str, Path] = {}
    for k, u in enumerate(units, start=1):
        rel = f"migrations/unit_{k}.json"
        _dump_json(bundle / rel, u)
        unit_paths[rel] = bundle / rel
    audit_path = "audit/cross_subject_audit.json"
    _dump_json(bundle / audit_path, audit)
    unit_paths[audit_path] = bundle / audit_path
    manifest = build_sealed_manifest(bundle / "main_suite.json", unit_paths, key=secret)
    generate_sha256_manifest(bundle)  # SHA256SUMS.json over the *.json data files (manifest written after)
    _dump_json(bundle / MANIFEST_NAME, manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a diagnostic or independently authored formal memory suite")
    parser.add_argument("--seed", default=None,
                        help="DEMO mode only: shuffle seed (public). Refused in sealed mode.")
    parser.add_argument("--private-pool", default="", help="Path to the PRIVATE material JSON (not in repo) -> sealed mode")
    parser.add_argument("--secret-file", default="",
                        help=f"Sealed mode: file holding the HMAC secret (else env {SECRET_ENV})")
    parser.add_argument("--out", default="", help="Output JSON path of the main suite (default: print summary only)")
    parser.add_argument("--audit-suite", help="Private cross-subject audit JSON to include in a sealed bundle")
    parser.add_argument("--formal", action="store_true",
                        help="Require independently authored private groups and pass the formal independence audit")
    parser.add_argument("--bundle-dir", default="",
                        help="Sealed mode: write main_suite.json + migrations/unit_{1..4}.json + SHA256SUMS.json + "
                             "sealed_manifest.json into this directory")
    args = parser.parse_args()

    if args.audit_suite and not (args.private_pool and args.bundle_dir):
        parser.error("--audit-suite requires --private-pool and --bundle-dir")
    if (args.bundle_dir or args.formal) and not args.private_pool:
        parser.error("--bundle-dir and --formal require a private material pool")
    if args.private_pool:
        if args.seed is not None:
            print("[ERROR] sealed mode refuses --seed (command lines are visible to other processes and the default "
                  f"is public); provide the secret via {SECRET_ENV} or --secret-file", file=sys.stderr)
            return 2
        secret = (Path(args.secret_file).read_text(encoding="utf-8").strip() if args.secret_file
                  else os.environ.get(SECRET_ENV))
        try:
            check_secret_strength(secret)
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
        formal = args.formal
        try:
            if args.bundle_dir:
                manifest = write_sealed_bundle(args.bundle_dir, secret, Path(args.private_pool), args.audit_suite,
                                               formal=formal)
                print(f"[OK] sealed bundle written to {args.bundle_dir} (suite_sha256={manifest['suite_sha256'][:12]}…, "
                      f"units={len(manifest['units'])})")
                print("[Mode] formal independence passed" if formal else "[Mode] private diagnostic layout")
                if not args.out:
                    return 0
                suite = json.loads((Path(args.bundle_dir) / "main_suite.json").read_text(encoding="utf-8"))
            else:
                suite = build_sealed_suite(seed=secret, private_pool=Path(args.private_pool), formal=formal)
        except (KeyError, OSError, ValueError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
    else:
        print("[WARN] DEMO mode: public pool, output is NOT SEALED and must not be used for a formal leaderboard.",
              file=sys.stderr)
        suite = build_sealed_suite(seed=args.seed if args.seed is not None else "SEALED_BLUEPRINT_2026")
    by_stratum: Dict[str, set] = {}
    qtypes: Dict[str, int] = {}
    for q in suite["questions"]:
        by_stratum.setdefault(q["stratum_id"], set()).add(q["fact_group_id"])
        qtypes[q["question_type"]] = qtypes.get(q["question_type"], 0) + 1
    per_stratum_counts = {k: len(v) for k, v in sorted(by_stratum.items())}
    print(
        f"[Generator] suite_id={suite['suite_id']} | sealed={suite['sealed']} | turns={len(suite['turns'])} | "
        f"questions={len(suite['questions'])} | per_stratum_fact_group_ids={per_stratum_counts} | qtypes={qtypes}"
    )
    if args.out:
        _dump_json(Path(args.out), suite)
        print(f"[OK] Wrote suite to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
