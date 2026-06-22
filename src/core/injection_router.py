"""Injection Router — 信号注入路由器。

负责将信号（RoundSignals 或 ClaimGraph 状态）翻译为条件性注入文本。
注入目标分为两类：主持人 prompt（宏观控场）和参与者 round_info（微观提示）。

设计原则：
- 每条规则是独立的 InjectionRule，包含触发条件和文本生成器
- 新增信号维度只需添加新规则，无需修改现有代码
- 规则按优先级排序，高优先级的注入文本排在前面
- ClaimGraph 规则通过 ClaimInjectionRule 独立管理
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from src.config import MonitorConfig
from src.core.round_monitor import RoundSignals

if TYPE_CHECKING:
    from src.core.claim_graph import ClaimGraph

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 注入规则数据结构
# ---------------------------------------------------------------------------

@dataclass
class InjectionRule:
    """一条注入规则：当条件满足时，生成注入文本到指定目标。"""
    name: str                                    # 规则名称（用于日志和调试）
    target: str                                  # "moderator" | "participant" | "both"
    condition: Callable[[RoundSignals], bool]    # 触发条件
    text_builder: Callable[[RoundSignals], str]  # 生成注入文本
    priority: int = 0                            # 优先级（高值排前面）


# ---------------------------------------------------------------------------
# Injection Router
# ---------------------------------------------------------------------------

class InjectionRouter:
    """信号注入路由器。持有注入规则集，根据 RoundSignals 生成注入文本。"""

    def __init__(self, config: MonitorConfig, rules: list[InjectionRule] | None = None):
        self.config = config
        self.rules = rules or self._default_rules()
        logger.info(f"InjectionRouter initialized with {len(self.rules)} rules: "
                     f"{[r.name for r in self.rules]}")

    def build_moderator_injection(self, signals: RoundSignals) -> str:
        """返回注入主持人 prompt 的文本。无问题时返回空字符串。"""
        parts = []
        for rule in sorted(self.rules, key=lambda r: r.priority, reverse=True):
            if rule.target in ("moderator", "both") and rule.condition(signals):
                text = rule.text_builder(signals)
                if text:
                    parts.append(text)
        return "\n".join(parts)

    def build_participant_injection(self, signals: RoundSignals) -> str:
        """返回注入参与者 round_info 的文本。无问题时返回空字符串。"""
        parts = []
        for rule in sorted(self.rules, key=lambda r: r.priority, reverse=True):
            if rule.target in ("participant", "both") and rule.condition(signals):
                text = rule.text_builder(signals)
                if text:
                    parts.append(text)
        return "\n".join(parts)

    def _default_rules(self) -> list[InjectionRule]:
        """从 config 构建默认注入规则集。"""
        cfg = self.config
        return [
            # --- 主持人注入规则（宏观控场）---

            # 0. 熔断机制：readability_score 连续 5 轮 > 0.8 → 主持人直接做翻译
            InjectionRule(
                name="circuit_breaker",
                target="moderator",
                condition=lambda s: s.consecutive_high_readability >= 5 and s.readability_score > 0.8,
                text_builder=lambda s: (
                    "⚠️ 【熔断】讨论的可读性已连续 5 轮处于极低水平。"
                    "请在本轮 notice 中：用不超过 3 句日常语言重新表述"
                    "最近讨论的核心分歧，然后抛出一个具体的、接地气的问题"
                    "把讨论拉回现实（如：'说得更直白一点，这到底是谁在什么时候做了什么决定？'）。"
                    "不要要求下一位发言者做概括——你自己来做。"
                ),
                priority=100,  # 最高优先级
            ),

            # 1. 密度警报：连续高密度 → 要求用故事替代新框架
            InjectionRule(
                name="density_alert",
                target="moderator",
                condition=lambda s: s.consecutive_high_density >= cfg.consecutive_high_trigger,
                text_builder=lambda s: (
                    f"⚠️ 【密度警报】最近{s.consecutive_high_density}轮每轮引入超过"
                    f"{cfg.density_high_threshold:.0f}个新概念。"
                    f"考虑要求一位参与者用一个具体故事而非新框架来发言。"
                ),
                priority=10,
            ),

            # 2. 着陆提示：长时间没有具体故事 → 安排生活场景
            InjectionRule(
                name="landing_prompt",
                target="moderator",
                condition=lambda s: s.rounds_since_story >= cfg.rounds_since_story_trigger,
                text_builder=lambda s: (
                    f"⚠️ 【着陆提示】已{s.rounds_since_story}轮没有出现具体故事或案例。"
                    f"考虑安排一位参与者用生活场景来落地当前讨论。"
                ),
                priority=8,
            ),

            # 3. 锚定提示：长时间未回锚原始问题 → 罗盘检查
            InjectionRule(
                name="anchor_prompt",
                target="moderator",
                condition=lambda s: s.rounds_since_anchor >= cfg.rounds_since_anchor_trigger,
                text_builder=lambda s: (
                    f"⚠️ 【锚定提示】已{s.rounds_since_anchor}轮未显式连接回原始问题。"
                    f"考虑在notice中做一次罗盘检查：'我们从原始问题出发，现在探索到了哪里？'"
                ),
                priority=6,
            ),

            # 4. 孤立概念清单：有概念长期未被引用 → 复用或退役
            InjectionRule(
                name="orphaned_concepts",
                target="moderator",
                condition=lambda s: len(s.orphaned_concepts) > 0,
                text_builder=lambda s: (
                    f"📋 【概念清单】以下概念已引入但近期未被使用："
                    f"{', '.join(s.orphaned_concepts[:5])}。"
                    f"可以要求参与者复用或显式退役。"
                ),
                priority=4,
            ),

            # 5. 可读性过载（新增）：连续高不可读 → 要求白话翻译
            InjectionRule(
                name="readability_overload",
                target="moderator",
                condition=lambda s: s.consecutive_high_readability >= cfg.readability_consecutive_trigger,
                text_builder=lambda s: (
                    f"⚠️ 【可读性过载】最近{s.consecutive_high_readability}轮讨论的学术密度持续偏高"
                    f"（抽象词汇占比{s.abstract_ratio:.0%}，长句占比{s.long_sentence_ratio:.0%}）。"
                    f"作为观众代言人，请打断当前的深度推演，邀请一位发言者用日常生活的具体场景"
                    f"把刚才的核心观点翻译成白话版。"
                ),
                priority=9,  # 高优先级：保护人类观众的理解
            ),

            # 6. 碎步循环检测：current_question 连续 N 轮未变 → 强制维度切换
            InjectionRule(
                name="stagnation_alert",
                target="moderator",
                condition=lambda s: s.consecutive_same_question >= 5,
                text_builder=lambda s: (
                    f"⚠️ 当前议题已连续 {s.consecutive_same_question} 轮未发生维度切换。"
                    f"请在本轮 notice 中强制总结当前讨论状态，并建议战略家切换维度。"
                ),
                priority=11,  # 高于 density_alert 的 10
            ),

            # --- 参与者注入规则（微观提示）---

            # 7. 呼吸空间建议：连续高密度 + 长时间没有故事 → 提醒用故事回应
            InjectionRule(
                name="breathing_hints",
                target="participant",
                condition=lambda s: (
                    s.consecutive_high_density >= cfg.consecutive_high_trigger
                    and s.rounds_since_story >= cfg.rounds_since_story_trigger
                ),
                text_builder=lambda s: f"💡 {cfg.breathing_suggestion}",
                priority=3,
            ),
        ]


# ---------------------------------------------------------------------------
# ClaimGraph 注入规则
# ---------------------------------------------------------------------------

@dataclass
class ClaimInjectionRule:
    """ClaimGraph 驱动的注入规则。"""
    name: str
    target: str  # "participant" | "all"
    condition: Callable[['ClaimGraph', str], bool]  # (graph, agent_id) -> bool
    text_builder: Callable[['ClaimGraph', str], str]  # (graph, agent_id) -> text
    priority: int = 0


class ClaimInjectionRouter:
    """ClaimGraph 信号注入路由器。

    与 InjectionRouter 平行，但数据源是 ClaimGraph 而非 RoundSignals。
    生成中性事实陈述，不包含指令性语言。
    """

    def __init__(self, rules: list[ClaimInjectionRule] | None = None):
        self.rules = rules or self._default_rules()

    def build_injection(self, graph: ClaimGraph, agent_id: str) -> str:
        """为指定 Agent 生成 ClaimGraph 驱动的注入文本。"""
        parts = []
        for rule in sorted(self.rules, key=lambda r: r.priority, reverse=True):
            if rule.condition(graph, agent_id):
                text = rule.text_builder(graph, agent_id)
                if text:
                    parts.append(text)
        return "\n".join(parts)

    def build_global_injection(self, graph: ClaimGraph) -> str:
        """生成全局注入文本（不针对特定 Agent）。"""
        parts = []
        for rule in sorted(self.rules, key=lambda r: r.priority, reverse=True):
            if rule.target == "all" and rule.condition(graph, ""):
                text = rule.text_builder(graph, "")
                if text:
                    parts.append(text)
        return "\n".join(parts)

    @staticmethod
    def _default_rules() -> list[ClaimInjectionRule]:
        """默认 ClaimGraph 注入规则。"""
        return [
            # 1. 未回应挑战（中性事实陈述，非指令）
            ClaimInjectionRule(
                name="unanswered_challenges",
                target="participant",
                condition=lambda g, aid: len(g.get_unresponded_pressure(aid)) > 0,
                text_builder=lambda g, aid: _build_unanswered_text(g, aid),
                priority=20,
            ),

            # 2. 认识论标签提醒（无根主张）
            ClaimInjectionRule(
                name="unverified_claims",
                target="participant",
                condition=lambda g, aid: _has_unverified_claims(g, aid),
                text_builder=lambda g, aid: _build_unverified_text(g, aid),
                priority=15,
            ),

            # 3. 全局：共识已形成
            ClaimInjectionRule(
                name="consensus_formed",
                target="all",
                condition=lambda g, _: len(g.get_consensus()) > 0,
                text_builder=lambda g, _: (
                    f"事实更新：目前已有 {len(g.get_consensus())} 项主张在讨论中未被挑战，"
                    f"被视为基本共识。"
                ),
                priority=5,
            ),

            # 4. 全局：新颖度下降
            ClaimInjectionRule(
                name="novelty_declining",
                target="all",
                condition=lambda g, _: g.compute_novelty() < 0.3,
                text_builder=lambda g, _: (
                    f"事实更新：近期新增论点数量减少（新颖度 {g.compute_novelty():.0%}）。"
                ),
                priority=3,
            ),
        ]


def _build_unanswered_text(graph: ClaimGraph, agent_id: str) -> str:
    """构建未回应挑战的中性事实陈述。"""
    pressure = graph.get_unresponded_pressure(agent_id)
    if not pressure:
        return ""
    lines = []
    for claim in pressure[:2]:
        children = graph.get_children(claim.id)
        challengers = [c for c in children if c.type.value == "rebuttal"]
        challenger_names = ", ".join(set(c.author for c in challengers)) if challengers else ""
        rounds = claim.survived_rounds
        if challenger_names:
            lines.append(
                f"事实更新：\"{claim.content[:40]}\"（由 {agent_id} 提出）"
                f"在第 {claim.round_introduced} 轮被 {challenger_names} 挑战，"
                f"已 {rounds} 轮未收到针对性回应。"
            )
        else:
            lines.append(
                f"事实更新：\"{claim.content[:40]}\" 已 {rounds} 轮未收到针对性回应。"
            )
    return "\n".join(lines)


def _has_unverified_claims(graph: ClaimGraph, agent_id: str) -> bool:
    """检查 Agent 是否有被打上 [Unverified] 标签的 Claim。"""
    from src.core.claim_types import GroundingTag
    for c in graph.get_by_author(agent_id):
        if c.grounding in (GroundingTag.UNVERIFIED, GroundingTag.LACKING_GROUNDING):
            return True
    return False


def _build_unverified_text(graph: ClaimGraph, agent_id: str) -> str:
    """构建无根主张的中性事实陈述。"""
    from src.core.claim_types import GroundingTag
    unverified = [
        c for c in graph.get_by_author(agent_id)
        if c.grounding in (GroundingTag.UNVERIFIED, GroundingTag.LACKING_GROUNDING)
    ]
    if not unverified:
        return ""
    claim = unverified[0]
    return (
        f"事实更新：\"{claim.content[:40]}\" 被标记为缺乏底层支撑"
        f"（认识论层级：{claim.epistemic_layer.value}）。"
    )
