"""Scheduler — 调度器。

回答"下一个谁说话"的问题。
不同模式有不同的调度策略，Scheduler 是可插拔的策略接口。

TerminationPolicy 统一管理终止条件。

内置调度器：
- PressureScheduler: 压力驱动（从 GraphPolicy 迁移）
- RoundRobinScheduler: 固定轮流
- GraphScheduler: 图谱驱动（整合 AgendaGraph + ClaimGraph）
"""
from __future__ import annotations

import logging
import math
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from edas.types import ModeState, PriorityResult

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# TerminationPolicy
# ──────────────────────────────────────────────

class TerminationPolicy:
    """终止策略。从 YAML 配置读取规则。"""

    def __init__(self, config: dict | None = None) -> None:
        config = config or {}
        self.min_rounds: int = config.get("min_rounds", 0)
        self.max_rounds: int = config.get("max_rounds", 999999)
        self.novelty_threshold: float | None = config.get("novelty_threshold")
        self.coverage_threshold: float | None = config.get("coverage_threshold")
        self.trigger: str | None = config.get("trigger")

    def should_continue(self, round_num: int, projections: dict) -> tuple[bool, str]:
        """返回 (是否继续, 原因)。"""
        # 硬性上限
        if round_num >= self.max_rounds:
            return False, f"达到最大轮次 {self.max_rounds}"

        # 硬性下限
        if round_num < self.min_rounds:
            return True, f"未达到最小轮次 {self.min_rounds}"

        # 新论点检测（需要 claim_graph projection）
        if self.novelty_threshold is not None:
            cg = projections.get("claim_graph")
            if cg is not None:
                state = cg.get_state()
                novelty = getattr(state, "novelty_score", 1.0)
                if novelty < self.novelty_threshold:
                    return False, f"新论点占比 {novelty:.0%} 低于阈值 {self.novelty_threshold:.0%}"

        # 覆盖度检测（需要 topic_coverage projection）
        if self.coverage_threshold is not None:
            tc = projections.get("topic_coverage")
            if tc is not None:
                state = tc.get_state()
                coverage = getattr(state, "coverage_percent", 0.0)
                if coverage >= self.coverage_threshold:
                    return False, f"话题覆盖 {coverage:.0%} 达到阈值 {self.coverage_threshold:.0%}"

        return True, "继续讨论"


# ──────────────────────────────────────────────
# Scheduler ABC
# ──────────────────────────────────────────────

class Scheduler(ABC):
    """调度器基类。

    输出的是优先级排序，不是"命令"。
    AgentRuntime 取排名第一的 Agent 执行。
    """

    def __init__(self, termination: TerminationPolicy | None = None) -> None:
        self.termination = termination or TerminationPolicy()

    @abstractmethod
    def compute_priority(
        self,
        agents: list[str],
        state: ModeState,
        projections: dict,
    ) -> PriorityResult:
        """计算本轮所有 Agent 的发言优先级。"""

    def should_continue(self, round_num: int, projections: dict) -> bool:
        """讨论是否应该继续。"""
        cont, reason = self.termination.should_continue(round_num, projections)
        if not cont:
            logger.info(f"终止讨论: {reason}")
        return cont


# ──────────────────────────────────────────────
# PressureScheduler — 压力驱动调度
# ──────────────────────────────────────────────

class PressureScheduler(Scheduler):
    """压力驱动调度器。

    从现有 GraphPolicy.compute_speaker_priority() 迁移逻辑。
    评分因素：沉默轮次、未回应挑战、被提及次数、连续发言惩罚。
    """

    # 权重常量
    SILENCE_WEIGHT: float = 35.0
    SILENCE_SATURATE: int = 4
    CLAIM_RESPONSE_WEIGHT: float = 30.0
    QUESTION_OWNER_WEIGHT: float = 15.0
    DIRECT_QUESTION_BONUS: float = 25.0
    MENTION_WEIGHT: float = 10.0
    CONSECUTIVE_PENALTY: float = -10.0
    RED_LINE_THRESHOLD: int = 3

    def compute_priority(
        self,
        agents: list[str],
        state: ModeState,
        projections: dict,
    ) -> PriorityResult:
        """计算优先级。基于 ClaimGraph 状态和历史行为。"""
        scores: dict[str, float] = {}
        details: dict[str, dict] = {}
        skip_ids: list[str] = []

        cg_state = getattr(state, "claim_graph", None)

        for agent_id in agents:
            score = 0.0
            info = {"agent_id": agent_id}

            # 1. 沉默轮次加权
            silence_rounds = self._get_silence_rounds(agent_id, projections)
            silence_score = min(silence_rounds, self.SILENCE_SATURATE) / self.SILENCE_SATURATE
            score += silence_score * self.SILENCE_WEIGHT
            info["silence"] = silence_rounds

            # 2. 红线：沉默 ≥3 轮强制最高分
            if silence_rounds >= self.RED_LINE_THRESHOLD:
                scores[agent_id] = 999.0
                info["red_line"] = True
                details[agent_id] = info
                continue

            # 3. 未回应挑战加权
            if cg_state is not None:
                pressure = getattr(cg_state, "unresponded_pressure", {})
                challenge_count = len(pressure.get(agent_id, []))
                score += challenge_count * self.CLAIM_RESPONSE_WEIGHT
                info["challenges"] = challenge_count

            # 4. 被直接提问加权
            direct_q = self._get_direct_questions(agent_id, projections)
            score += direct_q * self.DIRECT_QUESTION_BONUS
            info["direct_questions"] = direct_q

            # 5. 被提及加权
            mentions = self._get_mentions(agent_id, projections)
            score += mentions * self.MENTION_WEIGHT
            info["mentions"] = mentions

            # 6. 连续发言惩罚
            consecutive = self._get_consecutive(agent_id, projections)
            score += consecutive * self.CONSECUTIVE_PENALTY
            info["consecutive"] = consecutive

            # 7. 随机扰动（打破平局）
            score += random.uniform(0, 1)

            scores[agent_id] = round(score, 2)
            details[agent_id] = info

        # 排序
        ranked = sorted(scores.keys(), key=lambda aid: scores[aid], reverse=True)

        return PriorityResult(
            ranked_ids=ranked,
            scores=scores,
            skip_ids=skip_ids,
        )

    # ── 辅助方法（从 projections 读取数据）───

    def _get_silence_rounds(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 沉默轮次。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        # 从 recent_messages 中查找该 agent 最后一次发言的轮次
        recent = getattr(state, "recent_messages", [])
        if not recent:
            return 0
        current_round = max((m.get("round", 0) for m in recent), default=0)
        last_spoke = max(
            (m.get("round", 0) for m in recent if m.get("agent_id") == agent_id),
            default=0,
        )
        return current_round - last_spoke

    def _get_direct_questions(self, agent_id: str, projections: dict) -> int:
        """获取对 Agent 的直接提问数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        return sum(
            1 for m in recent
            if agent_id in m.get("mentions", []) and m.get("speech_type") == "question"
        )

    def _get_mentions(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 被提及次数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        return sum(1 for m in recent if agent_id in m.get("mentions", []))

    def _get_consecutive(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 连续发言次数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        if not recent:
            return 0
        consecutive = 0
        for m in reversed(recent):
            if m.get("agent_id") == agent_id:
                consecutive += 1
            else:
                break
        return consecutive


# ──────────────────────────────────────────────
# RoundRobinScheduler — 固定轮流
# ──────────────────────────────────────────────

class RoundRobinScheduler(Scheduler):
    """固定轮流调度器。严格按 Agent 列表顺序。"""

    def compute_priority(
        self,
        agents: list[str],
        state: ModeState,
        projections: dict,
    ) -> PriorityResult:
        scores = {aid: float(len(agents) - i) for i, aid in enumerate(agents)}
        return PriorityResult(ranked_ids=list(agents), scores=scores, skip_ids=[])


# ──────────────────────────────────────────────
# GraphScheduler — 图谱驱动调度
# ──────────────────────────────────────────────

class GraphScheduler(Scheduler):
    """图谱驱动调度器，综合议程图和论点图谱的调度策略。

    从 talk-graph 的 GraphPolicy 迁移逻辑。
    评分因素：
    - 沉默轮次（SILENCE_WEIGHT）
    - 未回应挑战（CLAIM_RESPONSE_WEIGHT）
    - 问题提出者（QUESTION_OWNER_WEIGHT）
    - 议程焦点（AGENDA_FOCUS_WEIGHT）
    - 被直接提问（DIRECT_QUESTION_BONUS）
    - 被提及（MENTION_WEIGHT）
    - 连续发言惩罚（CONSECUTIVE_PENALTY）

    与 PressureScheduler 的区别：
    - 额外考虑议程图的焦点节点
    - 问题提出者有额外加分
    - 支持议程终止条件
    """

    # 权重常量（来自 GraphPolicy）
    SILENCE_WEIGHT: float = 35.0
    SILENCE_SATURATE: int = 4
    CLAIM_RESPONSE_WEIGHT: float = 30.0
    QUESTION_OWNER_WEIGHT: float = 15.0
    AGENDA_FOCUS_WEIGHT: float = 20.0  # 新增：议程焦点权重
    DIRECT_QUESTION_BONUS: float = 25.0
    MENTION_WEIGHT: float = 10.0
    CONSECUTIVE_PENALTY: float = -10.0
    RED_LINE_THRESHOLD: int = 3

    def compute_priority(
        self,
        agents: list[str],
        state: ModeState,
        projections: dict,
    ) -> PriorityResult:
        """计算优先级。基于 ClaimGraph + AgendaGraph 状态。"""
        scores: dict[str, float] = {}
        details: dict[str, dict] = {}
        skip_ids: list[str] = []

        cg_state = getattr(state, "claim_graph", None)
        agenda_state = getattr(state, "agenda_graph", None)

        for agent_id in agents:
            score = 0.0
            info = {"agent_id": agent_id}

            # 1. 沉默轮次加权
            silence_rounds = self._get_silence_rounds(agent_id, projections)
            silence_score = min(silence_rounds, self.SILENCE_SATURATE) / self.SILENCE_SATURATE
            score += silence_score * self.SILENCE_WEIGHT
            info["silence"] = silence_rounds

            # 2. 红线：沉默 ≥3 轮强制最高分
            if silence_rounds >= self.RED_LINE_THRESHOLD:
                scores[agent_id] = 999.0
                info["red_line"] = True
                details[agent_id] = info
                continue

            # 3. 未回应挑战加权
            if cg_state is not None:
                pressure = getattr(cg_state, "unresponded_pressure", {})
                challenge_count = len(pressure.get(agent_id, []))
                score += challenge_count * self.CLAIM_RESPONSE_WEIGHT
                info["challenges"] = challenge_count

            # 4. 问题提出者加权（新增）
            if cg_state is not None and cg_state.focus_question:
                focus_q = self._find_question_owner(cg_state, cg_state.focus_question)
                if focus_q == agent_id:
                    score += self.QUESTION_OWNER_WEIGHT
                    info["question_owner"] = True

            # 5. 议程焦点加权（新增）
            if agenda_state is not None and agenda_state.current_node_id:
                current_node = self._find_agenda_node_owner(agenda_state, agenda_state.current_node_id)
                if current_node == agent_id:
                    score += self.AGENDA_FOCUS_WEIGHT
                    info["agenda_focus"] = True

            # 6. 被直接提问加权
            direct_q = self._get_direct_questions(agent_id, projections)
            score += direct_q * self.DIRECT_QUESTION_BONUS
            info["direct_questions"] = direct_q

            # 7. 被提及加权
            mentions = self._get_mentions(agent_id, projections)
            score += mentions * self.MENTION_WEIGHT
            info["mentions"] = mentions

            # 8. 连续发言惩罚
            consecutive = self._get_consecutive(agent_id, projections)
            score += consecutive * self.CONSECUTIVE_PENALTY
            info["consecutive"] = consecutive

            # 9. 随机扰动（打破平局）
            score += random.uniform(0, 1)

            scores[agent_id] = round(score, 2)
            details[agent_id] = info

        # 排序
        ranked = sorted(scores.keys(), key=lambda aid: scores[aid], reverse=True)

        return PriorityResult(
            ranked_ids=ranked,
            scores=scores,
            skip_ids=skip_ids,
        )

    def should_continue(self, round_num: int, projections: dict) -> bool:
        """判断讨论是否应继续。

        扩展了基类的终止条件，增加了议程图的终止判断。
        """
        # 基础终止条件
        cont, reason = self.termination.should_continue(round_num, projections)
        if not cont:
            logger.info(f"终止讨论: {reason}")
            return False

        # 议程图终止条件
        agenda = projections.get("agenda_graph")
        if agenda is not None:
            # 检查是否所有节点已覆盖
            if hasattr(agenda, "is_all_covered") and agenda.is_all_covered():
                logger.info("终止讨论: 所有议程节点已覆盖")
                return False

        return True

    # ── 辅助方法 ───────────────────────────────

    def _find_question_owner(self, cg_state, question_id: str) -> str | None:
        """查找问题的提出者。"""
        for node in cg_state.nodes:
            if node.id == question_id:
                return node.author
        return None

    def _find_agenda_node_owner(self, agenda_state, node_id: str) -> str | None:
        """查找议程节点的提出者。

        注意：AgendaNode 没有 author 字段，这里返回 None。
        如果需要支持节点提出者，需要在 AgendaNode 中添加 author 字段。
        """
        # AgendaNode 当前没有 author 字段
        # 如果需要支持，可以在这里添加逻辑
        return None

    def _get_silence_rounds(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 沉默轮次。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        if not recent:
            return 0
        current_round = max((m.get("round", 0) for m in recent), default=0)
        last_spoke = max(
            (m.get("round", 0) for m in recent if m.get("agent_id") == agent_id),
            default=0,
        )
        return current_round - last_spoke

    def _get_direct_questions(self, agent_id: str, projections: dict) -> int:
        """获取对 Agent 的直接提问数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        return sum(
            1 for m in recent
            if agent_id in m.get("mentions", []) and m.get("speech_type") == "question"
        )

    def _get_mentions(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 被提及次数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        return sum(1 for m in recent if agent_id in m.get("mentions", []))

    def _get_consecutive(self, agent_id: str, projections: dict) -> int:
        """获取 Agent 连续发言次数。"""
        memory = projections.get("memory")
        if memory is None:
            return 0
        state = memory.get_state()
        recent = getattr(state, "recent_messages", [])
        if not recent:
            return 0
        consecutive = 0
        for m in reversed(recent):
            if m.get("agent_id") == agent_id:
                consecutive += 1
            else:
                break
        return consecutive
