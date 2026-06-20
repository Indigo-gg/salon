"""纯规则引擎：基于对话状态计算每个 agent 的发言优先级 score。

替代原有的 LLM intent 调用（HandSignal），零 token 消耗。
score 用于决定本轮发言顺序，不依赖任何 LLM 判断。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.agents.base import DialoguePosition, compute_dialogue_position

if TYPE_CHECKING:
    from src.agents.base import BaseAgent
    from src.core.scheduling_state import SchedulingState
    from src.memory.stream import ConversationStream

logger = logging.getLogger(__name__)


@dataclass
class IntentEngineConfig:
    """规则引擎权重配置。"""
    silence_weight: float = 35.0       # 沉默加权上限
    question_weight: float = 25.0      # 被直接提问加分
    mention_weight: float = 15.0       # 被提及加分上限
    strategist_weight: float = 20.0    # 战略家推荐加分
    consecutive_penalty: float = 10.0  # 连续发言惩罚/轮
    frequency_penalty: float = 20.0    # 发言频率偏差惩罚系数
    position_named: float = 10.0       # NAMED 对话位置加分
    position_rejoin: float = 5.0       # REJOIN 对话位置加分
    silence_saturate: int = 3          # 沉默几轮后达到满分


@dataclass
class PriorityScore:
    """单个 agent 的优先级评分详情。"""
    agent_id: str
    score: float
    is_red_line: bool = False         # 沉默保护强制入选
    is_preferred: bool = False        # 战略家推荐
    silence_rounds: int = 0
    was_asked: bool = False
    mentions: int = 0
    consecutive: int = 0


@dataclass
class ScoringResult:
    """打分结果。"""
    scores: dict[str, float] = field(default_factory=dict)         # agent_id -> score
    details: dict[str, PriorityScore] = field(default_factory=dict)  # agent_id -> 详情
    ranked_ids: list[str] = field(default_factory=list)            # 按 score 降序排列

    @property
    def speakers(self) -> list[str]:
        """返回排序后的 speaker ID 列表。"""
        return self.ranked_ids


def compute_priority_scores(
    participants: list[BaseAgent],
    stream: ConversationStream,
    scheduling_state: SchedulingState,
    strategist_preferred: list[str] | None = None,
    config: IntentEngineConfig | None = None,
) -> ScoringResult:
    """计算每个 agent 的发言优先级 score。

    硬规则：
    - 沉默轮数 >= silence_threshold → score=999，强制入选（红牌）

    软打分：
    - 沉默加权：沉默越久 score 越高（0-35）
    - 被直接提问：有人在上轮用 Ask 类型提到了该 agent（+25）
    - 被提及：近期被其他人的发言提到（0-15）
    - 战略家推荐：在 preferred_agents 列表中（+20）
    - 连续发言惩罚：连续发言越多扣越重（-10/轮）
    - 发言频率偏差：高于平均频率则扣分
    - 对话位置加分：NAMED +10, REJOIN +5

    Args:
        participants: 参与者列表
        stream: 对话流（用于查询沉默轮数、提及次数等）
        scheduling_state: 调度状态（用于查询 silence_threshold、recent_speak_stats）
        strategist_preferred: 战略家推荐的 agent ID 列表
        config: 权重配置（默认使用 IntentEngineConfig）

    Returns:
        ScoringResult 包含 score dict、详情和排序后的 ID 列表
    """
    cfg = config or IntentEngineConfig()
    preferred_set = set(strategist_preferred or [])

    all_ids = [a.agent_id for a in participants]
    min_speakers = len(all_ids) // 2 + 1
    threshold = scheduling_state.silence_threshold(len(all_ids), min_speakers)
    recent_stats = scheduling_state.get_recent_speak_stats()

    # 计算平均发言频率
    ratios = [s.get("ratio", 0) for s in recent_stats.values()]
    avg_ratio = sum(ratios) / len(ratios) if ratios else 0

    result = ScoringResult()

    for agent in participants:
        aid = agent.agent_id
        silence = stream.count_rounds_since_last_spoke(aid)
        mentions = stream.count_recent_mentions(aid, window=3)
        asked = stream.was_directly_asked(aid)
        consecutive = stream.count_consecutive_speaks(aid)
        ratio = recent_stats.get(aid, {}).get("ratio", 0)

        # === 硬规则：红牌 ===
        if silence >= threshold:
            detail = PriorityScore(
                agent_id=aid, score=999.0, is_red_line=True,
                silence_rounds=silence, was_asked=asked,
                mentions=mentions, consecutive=consecutive,
            )
            result.scores[aid] = 999.0
            result.details[aid] = detail
            continue

        # === 软打分 ===
        score = 0.0

        # 沉默加权（0-silence_weight）
        score += min(silence / max(cfg.silence_saturate, 1), 1.0) * cfg.silence_weight

        # 被直接提问
        if asked:
            score += cfg.question_weight

        # 被提及（0-mention_weight）
        if mentions > 0:
            score += min(mentions / 2, 1.0) * cfg.mention_weight

        # 战略家推荐
        is_preferred = aid in preferred_set
        if is_preferred:
            score += cfg.strategist_weight

        # 连续发言惩罚
        score -= consecutive * cfg.consecutive_penalty

        # 发言频率偏差惩罚
        score -= (ratio - avg_ratio) * cfg.frequency_penalty

        # 对话位置加分
        recent_msgs = stream.get_recent_round_messages(max_rounds=3)
        position = compute_dialogue_position(
            aid, agent.name, recent_msgs, silence,
        )
        if position == DialoguePosition.NAMED:
            score += cfg.position_named
        elif position == DialoguePosition.REJOIN:
            score += cfg.position_rejoin

        score = max(score, 0.0)

        detail = PriorityScore(
            agent_id=aid, score=score, is_red_line=False,
            is_preferred=is_preferred,
            silence_rounds=silence, was_asked=asked,
            mentions=mentions, consecutive=consecutive,
        )
        result.scores[aid] = score
        result.details[aid] = detail

    # 按 score 降序排列
    result.ranked_ids = sorted(result.scores.keys(), key=lambda aid: result.scores[aid], reverse=True)

    logger.info(
        f"IntentEngine: scores = {', '.join(f'{aid}={result.scores[aid]:.1f}' for aid in result.ranked_ids)}"
    )

    return result
