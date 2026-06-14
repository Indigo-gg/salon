"""SessionController——聚合所有状态机，统一调度轮次推进。

SessionController 持有 DimensionState、PhaseState、SchedulingState、QualityGate，
统一调度它们的 update() 顺序和信号传递。salon.py 通过 SessionController
获取 RoundDirective，不再直接操作各状态机。

用法：
    from src.core.session_controller import SessionController

    ctrl = SessionController(roadmap, config, scheduling_state)
    directive = ctrl.advance_round(round_num, anchor_quality)
    # directive.phase, directive.dimension_id, directive.should_switch_dim ...
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from src.core.dimension_state import DimensionState
from src.core.phase_state import PhaseState
from src.core.quality_gate import QualityGate

if TYPE_CHECKING:
    from src.agents.strategist import DiscussionRoadmap, StrategyOutput, StrategyOutputV2
    from src.config import SalonConfig
    from src.core.agenda_graph import AgendaGraph
    from src.core.scheduling_state import SchedulingState

logger = logging.getLogger(__name__)


class RoundDirective:
    """SessionController 输出的本轮指令集——execute_round() 的唯一输入。

    替代原来散落在各处的状态查询，集中提供本轮所有状态决策结果。
    """

    def __init__(
        self,
        dimension_id: str,
        dimension_label: str,
        phase: str,
        should_switch_dim: bool,
        switch_reason: str,
        uncovered_dims: list[str],
        previous_dimension_summary: str = "",
        current_question: str = "",
        discussion_intent: str = "",
    ):
        self.dimension_id = dimension_id
        self.dimension_label = dimension_label
        self.phase = phase
        self.should_switch_dim = should_switch_dim
        self.switch_reason = switch_reason
        self.uncovered_dims = uncovered_dims
        self.previous_dimension_summary = previous_dimension_summary
        # v2: 议程图驱动的字段
        self.current_question = current_question
        self.discussion_intent = discussion_intent

    def __repr__(self) -> str:
        return (
            f"RoundDirective(dim={self.dimension_id}, phase={self.phase}, "
            f"switch={self.should_switch_dim}, uncovered={len(self.uncovered_dims)}, "
            f"question={self.current_question[:30] if self.current_question else ''})"
        )


class SessionController:
    """聚合所有状态机，统一调度轮次推进。"""

    def __init__(
        self,
        roadmap: DiscussionRoadmap,
        config: SalonConfig,
        scheduling_state: SchedulingState,
        agenda_graph: AgendaGraph | None = None,
    ):
        self.config = config
        self.dimension = DimensionState(roadmap, config)
        self.phase = PhaseState(config)
        self.scheduling = scheduling_state
        self.quality_gate = QualityGate(config)
        self._last_directive: RoundDirective | None = None
        # v2: 议程图（可选，如果提供则替代 DimensionState 的部分功能）
        self.agenda_graph = agenda_graph
        # 同步 max_dynamic_nodes 到 AgendaGraph
        if self.agenda_graph:
            self.agenda_graph.MAX_DYNAMIC_NODES = config.agenda.max_dynamic_nodes

    def advance_round(
        self,
        round_num: int,
        anchor_quality: str = "unknown",
        interaction_density: float = 1.0,
    ) -> RoundDirective:
        """
        每轮开始时调用，返回本轮的完整指令集。

        调度顺序（顺序敏感）：
        1. DimensionState.advance_round() — 更新维度轮次计数
        2. 维度/节点切换检查（AgendaGraph 优先，DimensionState 兜底）
        3. PhaseState.update() — 更新阶段
        4. 组装 RoundDirective — 供 execute_round() 使用

        Args:
            interaction_density: 上一轮的互动密度（0-1），由 salon.py 从
                RawSignals 的 reference_density + stance_opposition 计算。
                默认 1.0（无数据时不干预）。
        """
        # 1. 维度推进
        self.dimension.advance_round(round_num)

        # 2. 维度/节点切换检查
        novelty = self.scheduling.get_latest_novelty()
        speeches_since_novel = self.scheduling.speeches_since_novel

        if self.agenda_graph:
            # v2: 使用 AgendaGraph
            switch, reason = self._check_agenda_switch(
                round_num, anchor_quality, novelty, speeches_since_novel,
            )
            if switch:
                next_node = self.agenda_graph.get_next_node()
                if next_node:
                    self.agenda_graph.advance_node(next_node.id)
                    reason = f"切换到问题: {next_node.question[:50]}"
            # 同步更新 DimensionState（保持兼容）
            self.dimension.switch_to_next(round_num)
        else:
            # v1: 使用 DimensionState
            switch, reason = self.dimension.check_switch_needed(
                round_num, anchor_quality, novelty, speeches_since_novel,
                interaction_density,
            )
            if switch:
                self.dimension.switch_to_next(round_num)

        # 3. 阶段推进
        uncovered = self.dimension.get_uncovered_dimensions()
        dim_covered = self.dimension.is_current_covered()

        # 检查 SchedulingState 的枯竭信号
        exhaustion_signal = self._check_exhaustion()

        new_phase = self.phase.update(
            round_num=round_num,
            dimension_fully_covered=dim_covered,
            uncovered_dims=len(uncovered),
            exhaustion_signal=exhaustion_signal,
        )

        # 4. 组装指令
        current_question = ""
        if self.agenda_graph:
            current_node = self.agenda_graph.get_current_node()
            if current_node:
                current_question = current_node.question
                self.agenda_graph.increment_rounds(current_node.id)

        directive = RoundDirective(
            dimension_id=self.dimension.current_dimension_id,
            dimension_label=self.dimension.current_dimension.label,
            phase=new_phase,
            should_switch_dim=switch,
            switch_reason=reason,
            uncovered_dims=uncovered,
            previous_dimension_summary=self.dimension.previous_dimension_summary,
            current_question=current_question,
        )
        self._last_directive = directive

        logger.info(f"[SessionController] Round {round_num}: {directive}")
        return directive

    def _check_agenda_switch(
        self,
        round_num: int,
        anchor_quality: str,
        novelty: float,
        speeches_since_novel: int,
    ) -> tuple[bool, str]:
        """使用 AgendaGraph 检查是否需要切换问题节点。"""
        if not self.agenda_graph:
            return False, ""

        current_node = self.agenda_graph.get_current_node()
        if not current_node:
            return False, ""

        agenda_cfg = self.config.agenda

        # 规则1：轮次超时
        if current_node.rounds_discussed >= agenda_cfg.max_rounds_per_node:
            return True, f"问题已讨论 {current_node.rounds_discussed} 轮，达到上限"

        # 规则2：连续低覆盖
        if anchor_quality in ("ignored", "token"):
            return True, f"参与者无法实质性回应当前问题"

        # 规则3：话题枯竭
        if (speeches_since_novel >= agenda_cfg.speeches_since_novel_threshold
                and current_node.rounds_discussed >= agenda_cfg.min_rounds_before_switch):
            return True, f"连续 {speeches_since_novel} 轮无新观点"

        return False, ""

    def apply_agenda_updates(self, updates: list) -> None:
        """处理战略家的议程图更新操作。

        优先级规则：代码判断 > LLM 建议。
        违反约束的操作静默忽略 + 日志警告，不触发重试。
        """
        if not self.agenda_graph or not updates:
            return

        for update in updates:
            action = update.action
            node_id = update.node_id

            if action == "add":
                from src.core.agenda_graph import AgendaNode, NodeStatus
                if not update.question:
                    logger.warning(f"[SessionController] agenda_update add 缺少 question，忽略")
                    continue
                new_node = AgendaNode(
                    id=node_id,
                    question=update.question,
                    dynamically_added=True,
                )
                self.agenda_graph.add_node(new_node)

            elif action == "park":
                if node_id == self.agenda_graph.current_node_id:
                    logger.warning(f"[SessionController] 不允许 park 当前活跃节点 {node_id}，忽略")
                    continue
                self.agenda_graph.park_node(node_id)

            elif action == "unpark":
                self.agenda_graph.unpark_node(node_id)

            elif action == "merge":
                target = self.agenda_graph.get_node(update.merge_into) if update.merge_into else None
                if target and target.status.value == "active":
                    logger.warning(f"[SessionController] 不允许 merge 到活跃节点 {update.merge_into}，忽略")
                    continue
                # merge 操作：将 node_id 的内容合并到 merge_into，然后删除 node_id
                if node_id in self.agenda_graph.nodes:
                    del self.agenda_graph.nodes[node_id]
                    logger.info(f"[SessionController] 合并节点 {node_id} -> {update.merge_into}")

    def _check_exhaustion(self) -> bool:
        """检查 SchedulingState 是否检测到话题枯竭。

        当连续低新颖度发言超过动态阈值时，返回 True。
        PhaseState 会据此判断是否需要从 EXPLORATION → DEEPENING。
        """
        dyn = self.scheduling.dynamic_thresholds(
            len(self.scheduling.consecutive_silence) + 1  # 估算参与者数
        )
        return self.scheduling.speeches_since_novel >= dyn.get("topic_shift", 12)

    def validate_strategy(self, output: StrategyOutput) -> StrategyOutput:
        """战略家输出后，运行质量门验证。"""
        return self.quality_gate.validate_strategy_output(
            output, self.dimension, self.scheduling
        )

    def record_anchor_coverage(self, quality: str) -> None:
        """记录当前维度的锚点覆盖质量（由记录员分析结果驱动）。"""
        self.dimension.record_coverage(self.dimension.current_dimension_id, quality)

    def set_dimension_summary(self, summary: str) -> None:
        """注入当前维度的讨论总结（在维度切换前调用）。

        当维度切换发生时，此总结会保存到 DimensionState.previous_dimension_summary，
        供战略家在新维度的 CoT 中引用，实现维度间的自然过渡。
        """
        self.dimension.previous_dimension_summary = summary

    @property
    def last_directive(self) -> RoundDirective | None:
        """上一轮的指令（供其他组件查询当前状态）。"""
        return self._last_directive
