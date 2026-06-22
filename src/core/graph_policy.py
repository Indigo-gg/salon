"""GraphPolicy——纯代码的图谱驱动决策引擎。

零 LLM 调用。替代 Moderator LLM + Strategist 的图谱相关职责。
职责：
- 计算本轮焦点问题（替代 Strategist 的 current_question）
- 计算发言优先级（增强 IntentEngine，新增 claim-response 权重）
- 生成中性事实通知（替代 Moderator LLM 的 notice）
- 行为警告信号注入
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.core.claim_types import Claim, ClaimStatus, ClaimType, QuestionStatus
from src.core.injection_router import ClaimInjectionRouter

if TYPE_CHECKING:
    from src.core.claim_graph import ClaimGraph
    from src.core.scheduling_state import SchedulingState
    from src.memory.stream import ConversationStream

logger = logging.getLogger(__name__)


@dataclass
class RoundFocus:
    """本轮焦点——替代 RoundDirective 中与图谱相关的部分。"""

    focus_question_id: str = ""
    focus_question_content: str = ""
    pressure_claims: list[Claim] = field(default_factory=list)
    should_continue: bool = True
    notice: str = ""
    phase: str = "EXPLORATION"
    dimension_id: str = ""
    dimension_label: str = ""


@dataclass
class SpeakerScore:
    """单个 Agent 的发言优先级分数。"""
    agent_id: str
    base_score: float = 0.0          # IntentEngine 基础分
    claim_response_score: float = 0.0  # 有未回应挑战的加分
    question_owner_score: float = 0.0  # 当前问题的提出者加分
    total: float = 0.0


@dataclass
class PriorityResult:
    """发言优先级计算结果。"""
    scores: dict[str, float] = field(default_factory=dict)
    details: dict[str, SpeakerScore] = field(default_factory=dict)
    ranked_ids: list[str] = field(default_factory=list)


class GraphPolicy:
    """纯代码图谱驱动决策引擎。"""

    def __init__(self):
        self._claim_router = ClaimInjectionRouter()

    # 权重配置
    CLAIM_RESPONSE_WEIGHT = 30.0   # 有未回应挑战的加分
    QUESTION_OWNER_WEIGHT = 15.0   # 当前问题的提出者加分
    SILENCE_WEIGHT = 35.0          # 沉默轮数权重（饱和点）
    SILENCE_SATURATE = 4           # 沉默轮数饱和点
    DIRECT_QUESTION_BONUS = 25.0   # 被直接提问的加分
    MENTION_WEIGHT = 10.0          # 被提及的权重
    CONSECUTIVE_PENALTY = -10.0    # 连续发言的惩罚
    RED_LINE_THRESHOLD = 3         # 红牌保护：沉默超过此轮数强制发言

    def compute_round_focus(
        self,
        graph: ClaimGraph,
        round_num: int,
        current_question_id: str = "",
        current_phase: str = "EXPLORATION",
        dimension_id: str = "",
        dimension_label: str = "",
    ) -> RoundFocus:
        """计算本轮焦点：聚焦问题 + 必须回应的 Claim + 终止判断。"""
        # 1. 终止判断
        should_continue = graph.should_continue()
        if not should_continue:
            return RoundFocus(
                should_continue=False,
                phase="CLOSING",
                notice="所有问题已充分讨论，进入总结阶段。",
            )

        # 2. 聚焦问题
        focus = graph.get_focus_question(current_question_id)
        focus_qid = focus.id if focus else ""
        focus_content = focus.content if focus else ""

        # 3. 收集所有需要回应的压力 Claim（所有参与者的）
        all_pressure = []
        for claim in graph.get_challenged_claims():
            all_pressure.append(claim)

        # 4. 生成中性事实通知
        notice = self._generate_notice(graph, focus, all_pressure, round_num)

        return RoundFocus(
            focus_question_id=focus_qid,
            focus_question_content=focus_content,
            pressure_claims=all_pressure,
            should_continue=True,
            notice=notice,
            phase=current_phase,
            dimension_id=dimension_id,
            dimension_label=dimension_label,
        )

    def compute_speaker_priority(
        self,
        graph: ClaimGraph,
        participants: list,
        stream: ConversationStream,
        scheduling_state: SchedulingState | None = None,
        focus_question_id: str = "",
    ) -> PriorityResult:
        """计算发言优先级（增强版，含 claim-response 权重）。

        基础逻辑复用 IntentEngine 的因素，新增：
        - claim_response_score: 有未回应挑战的 Agent 加分
        - question_owner_score: 当前问题的提出者加分
        """
        scores: dict[str, float] = {}
        details: dict[str, SpeakerScore] = {}

        participant_ids = [a.agent_id for a in participants]

        for agent in participants:
            aid = agent.agent_id
            score = SpeakerScore(agent_id=aid)

            # 基础分：沉默轮数
            silence_rounds = stream.count_rounds_since_spoke(aid)
            silence_score = min(silence_rounds, self.SILENCE_SATURATE) * (self.SILENCE_WEIGHT / self.SILENCE_SATURATE)
            score.base_score += silence_score

            # 红牌保护：沉默超过阈值直接拉满
            if silence_rounds >= self.RED_LINE_THRESHOLD:
                score.base_score = 999.0
                score.total = score.base_score
                scores[aid] = score.total
                details[aid] = score
                continue

            # 被直接提问
            if stream.was_directly_asked(aid, participant_ids):
                score.base_score += self.DIRECT_QUESTION_BONUS

            # 被提及
            mentions = stream.count_recent_mentions(aid, max_rounds=2)
            score.base_score += min(mentions, 3) * (self.MENTION_WEIGHT / 3)

            # 连续发言惩罚
            consecutive = stream.count_consecutive_speaks(aid)
            if consecutive > 1:
                score.base_score += self.CONSECUTIVE_PENALTY * (consecutive - 1)

            # === 新增：claim-response 权重 ===
            pressure = graph.get_unresponded_pressure(aid)
            if pressure:
                # 有未回应挑战 → 大幅加分
                score.claim_response_score = self.CLAIM_RESPONSE_WEIGHT
                # 多个未回应挑战 → 额外加成（但有上限）
                score.claim_response_score += min(len(pressure) - 1, 2) * 5.0

            # === 新增：问题提出者加分 ===
            if focus_question_id:
                focus_q = graph.get_by_id(focus_question_id)
                if focus_q and focus_q.author == aid:
                    score.question_owner_score = self.QUESTION_OWNER_WEIGHT

            score.total = score.base_score + score.claim_response_score + score.question_owner_score
            scores[aid] = score.total
            details[aid] = score

        # 排序
        ranked = sorted(scores.keys(), key=lambda aid: scores[aid], reverse=True)

        logger.info(
            "[GraphPolicy] Speaker priority: %s",
            {aid: f"{scores[aid]:.1f}" for aid in ranked[:5]}
        )

        return PriorityResult(scores=scores, details=details, ranked_ids=ranked)

    def generate_notice(self, graph: ClaimGraph, focus: RoundFocus, round_num: int) -> str:
        """生成中性事实通知（替代 Moderator LLM 的 notice）。"""
        return self._generate_notice(
            graph,
            graph.get_by_id(focus.focus_question_id) if focus.focus_question_id else None,
            focus.pressure_claims,
            round_num,
        )

    def _generate_notice(
        self,
        graph: ClaimGraph,
        focus_question: Claim | None,
        pressure_claims: list[Claim],
        round_num: int,
    ) -> str:
        """生成中性事实通知。"""
        parts = []

        # 1. 聚焦问题
        if focus_question:
            coverage = graph.get_question_coverage(focus_question.id)
            parts.append(f"本轮聚焦：{focus_question.content}（覆盖度 {coverage:.0%}）")

        # 2. 未回应挑战统计
        challenged = graph.get_challenged_claims()
        if challenged:
            # 按作者分组
            by_author: dict[str, list[Claim]] = {}
            for c in challenged:
                by_author.setdefault(c.author, []).append(c)
            for author, claims in by_author.items():
                if len(claims) == 1:
                    parts.append(f"{author} 有 1 项论点被挑战后未回应")
                else:
                    parts.append(f"{author} 有 {len(claims)} 项论点被挑战后未回应")

        # 3. 共识统计
        consensus = graph.get_consensus()
        if consensus and round_num > 3:
            parts.append(f"已达成 {len(consensus)} 项共识")

        # 4. 新颖度
        novelty = graph.compute_novelty()
        if novelty < 0.3:
            parts.append("近期新论点减少，请考虑引入新视角或深化现有讨论")

        return " | ".join(parts) if parts else ""

    def get_pressure_for_agent(self, graph: ClaimGraph, agent_id: str) -> str:
        """为指定 Agent 生成个人化的压力注入文本（通过 ClaimInjectionRouter）。

        中性事实陈述，不包含指令性语言。
        """
        return self._claim_router.build_injection(graph, agent_id)
