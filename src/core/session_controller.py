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
        should_elevate: bool = False,
        elevate_reason: str = "",
        # 叙事弧线字段
        arc_phase: str = "",
        arc_phase_hint: str = "",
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
        # 拔高信号：不切换维度，但从细节中提炼抽象原则
        self.should_elevate = should_elevate
        self.elevate_reason = elevate_reason
        # 叙事弧线
        self.arc_phase = arc_phase
        self.arc_phase_hint = arc_phase_hint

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
        # 健康度信号追踪（由记录员 analyze_round 输出驱动）
        self._consecutive_abstraction_descending: int = 0
        self._force_dimension_switch: bool = False  # topic_relevance=="off_topic" 时置 True

        # 叙事弧线状态（简化：固定为 contention，不再做弧线计算）
        self._last_seen_stage_id: str | None = None
        self.arc_phase: str = "contention"
        self.arc_phase_hint: str = ""

    def advance_round(
        self,
        round_num: int,
        anchor_quality: str = "unknown",
        interaction_density: float = 1.0,
        claim_graph=None,  # ClaimGraph，可选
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

        # 1a. 叙事弧线：Stage 变化检测（单一事实来源）
        if self.agenda_graph:
            current_node = self.agenda_graph.get_current_node()
            if current_node:
                current_stage_id = current_node.parent_stage or current_node.id
                if current_stage_id != self._last_seen_stage_id:
                    old_stage_id = self._last_seen_stage_id
                    self._last_seen_stage_id = current_stage_id
                    # Stage 变化了——推进 DimensionState 游标 + 弧线重置
                    self.dimension.switch_to_next(round_num)
                    # switch_to_next 已重置 dim_round_count=0 和 has_spoken_in_current_dim
                    logger.info(
                        f"[ArcReset] Stage 变更: {old_stage_id} -> {current_stage_id}, "
                        f"dim={self.dimension.current_dimension_id}, dim_round_count 重置为 0"
                    )
                else:
                    # 同一个 Stage，dim_round_count 已由 dimension.advance_round() 正常累加
                    pass

        # 1b. 叙事弧线（简化：固定为 contention）
        # 实际最大轮次：取维度上限和节点上限的较小值
        if self.agenda_graph:
            current_node = self.agenda_graph.get_current_node()
            if current_node:
                parent_stage = current_node.parent_stage or current_node.id
                nodes_in_stage = [
                    n for n in self.agenda_graph.nodes.values()
                    if (n.parent_stage or n.id) == parent_stage
                ]
                max_node_rounds = len(nodes_in_stage) * self.config.agenda.max_rounds_per_node
                effective_max = min(self.dimension.max_rounds_per_dim, max_node_rounds)
            else:
                effective_max = self.dimension.max_rounds_per_dim
        else:
            effective_max = self.dimension.max_rounds_per_dim

        # 弧线阶段简化：固定为 contention（不再做弧线计算）
        self.arc_phase = "contention"
        self.arc_phase_hint = ""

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
                    old_node = self.agenda_graph.get_current_node()
                    if old_node:
                        # 记录覆盖质量（DimensionState 游标由 Stage 变化检测驱动）
                        self.dimension.record_coverage(
                            old_node.parent_stage or old_node.id,
                            "deep",
                            source="agenda_switch",
                        )
                    self.agenda_graph.advance_node(next_node.id)
                    reason = f"切换到问题: {next_node.question[:50]}"
        else:
            # v1: 使用 DimensionState
            switch, reason = self.dimension.check_switch_needed(
                round_num, anchor_quality, novelty, speeches_since_novel,
                interaction_density,
            )
            if switch:
                self.dimension.switch_to_next(round_num)

        # 2a. 健康度信号强制切换（由记录员 topic_relevance=="off_topic" 触发）
        if not switch and self.should_force_dimension_switch():
            switch = True
            reason = "记录员检测到严重偏题，强制切换维度"
            self.dimension.switch_to_next(round_num)

        # 2a+. 认知终止开关：ClaimGraph 状态驱动的维度切换
        if not switch and claim_graph is not None:
            kill_switch_reason = self._check_claim_graph_kill_switch(claim_graph, round_num)
            if kill_switch_reason:
                switch = True
                reason = kill_switch_reason
                self.dimension.switch_to_next(round_num)

        # 2b. 拔高信号检查（不切换维度，但要求战略家生成拔高问题）
        elevate, elevate_reason = self.dimension.check_elevation_needed()

        # 3. 阶段推进
        uncovered = self.dimension.get_uncovered_dimensions()
        dim_covered = self.dimension.is_current_covered()

        # 更新维度覆盖率指标
        total_dims = len(self.dimension.dimension_sequence)
        covered_count = total_dims - len(uncovered)
        if total_dims > 0:
            self.scheduling.dimension_coverage_ratio = covered_count / total_dims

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
            should_elevate=elevate,
            elevate_reason=elevate_reason,
            arc_phase=self.arc_phase,
            arc_phase_hint=self.arc_phase_hint,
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

        # 诊断日志：记录每轮的切换判断输入
        logger.info(
            f"[AgendaSwitch] round={round_num} node={current_node.id} "
            f"rounds_discussed={current_node.rounds_discussed} "
            f"anchor_quality={anchor_quality} novelty={novelty:.2f} "
            f"speeches_since_novel={speeches_since_novel}"
        )

        # 规则1：轮次超时
        if current_node.rounds_discussed >= agenda_cfg.max_rounds_per_node:
            return True, f"问题已讨论 {current_node.rounds_discussed} 轮，达到上限"

        # 规则2：连续低覆盖（包含 "surface"——表面回应持续多轮也应触发）
        if anchor_quality in ("ignored", "token", "surface"):
            return True, f"参与者无法实质性回应当前问题（质量: {anchor_quality}）"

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
                # 自动挂载到最后一个 Stage，确保节点可被序列化和选中
                last_stage = self.agenda_graph.stages[-1] if self.agenda_graph.stages else None
                parent_stage = last_stage.id if last_stage else ""
                # exploration_order 设为当前最大值+1，排在预定义节点之后
                max_order = max(
                    (n.exploration_order for n in self.agenda_graph.nodes.values()),
                    default=0,
                )
                new_node = AgendaNode(
                    id=node_id,
                    question=update.question,
                    dynamically_added=True,
                    parent_stage=parent_stage,
                    exploration_order=max_order + 1,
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

    def validate_strategy(self, output: StrategyOutput, compass=None) -> StrategyOutput:
        """战略家输出后，运行质量门验证。"""
        return self.quality_gate.validate_strategy_output(
            output, self.dimension, self.scheduling, compass=compass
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

    def consume_health_signals(self, analysis) -> None:
        """消费记录员的健康度指标，转化为状态机信号。

        - abstraction_drift == "descending" 连续 3 轮 → 触发拔高信号
        - repetition_flag == True → 增加枯竭计数
        - topic_relevance == "off_topic" → 标记强制维度切换

        Args:
            analysis: RoundAnalysis 实例（scribe 的结构化分析输出）
        """
        if analysis is None:
            return

        # 1. 抽象度下降追踪
        if analysis.abstraction_drift == "descending":
            self._consecutive_abstraction_descending += 1
            if self._consecutive_abstraction_descending >= 3:
                logger.info(
                    f"[SessionController] 连续 {self._consecutive_abstraction_descending} 轮抽象度下降，"
                    f"触发拔高信号"
                )
                # 通过 DimensionState 的拔高机制注入（不切换维度，只提升抽象层级）
                self.dimension._elevated_this_dim = False  # 允许再次触发拔高
        else:
            self._consecutive_abstraction_descending = 0

        # 2. 重复标记 → 增加枯竭信号
        if analysis.repetition_flag:
            # 人为增加 speeches_since_novel 计数，加速枯竭检测
            self.scheduling.speeches_since_novel += 2
            logger.info(
                f"[SessionController] 检测到重复发言 (repetition_flag=True)，"
                f"speeches_since_novel 增至 {self.scheduling.speeches_since_novel}"
            )

        # 3. 偏题检测 → 强制维度切换
        if analysis.topic_relevance == "off_topic":
            self._force_dimension_switch = True
            logger.warning(
                f"[SessionController] 检测到严重偏题 (topic_relevance=off_topic)，"
                f"下一轮将强制切换维度"
            )

    def should_force_dimension_switch(self) -> bool:
        """检查是否有强制维度切换信号（由 consume_health_signals 设置）。"""
        if self._force_dimension_switch:
            self._force_dimension_switch = False  # 一次性信号，消费后重置
            return True
        return False

    def _check_claim_graph_kill_switch(self, claim_graph, round_num: int) -> str:
        """认知终止开关：基于 ClaimGraph 状态判断是否应强制切换维度。

        返回切换原因（空字符串表示不需要切换）。

        触发条件（满足任一）：
        1. 当前问题下所有 Claim 都已被挑战且无人回应（死胡同）
        2. 当前问题下连续多轮无新增 Claim（枯竭）
        3. 当前问题的覆盖度已超过 0.8 且有至少 2 个不同作者
        """
        # 获取当前焦点问题
        current_qid = ""
        if self.agenda_graph:
            node = self.agenda_graph.get_current_node()
            if node:
                current_qid = node.id
        elif self._last_directive:
            current_qid = self._last_directive.dimension_id

        if not current_qid:
            return ""

        # 条件 1：死胡同——所有 Claim 都被挑战且原作者未回应
        claims = claim_graph.get_claims_for_question(current_qid)
        if claims and len(claims) >= 2:
            all_challenged = all(
                c.status.value in ("challenged", "abandoned", "conceded")
                for c in claims
                if c.type.value != "question"
            )
            if all_challenged:
                return f"图谱终止：问题 {current_qid} 下所有 Claim 均被挑战或放弃（死胡同）"

        # 条件 2：枯竭——最近 3 轮无新增 Claim
        if claims:
            max_round = max(c.round_introduced for c in claims)
            if round_num - max_round >= 3 and len(claims) >= 2:
                return f"图谱终止：问题 {current_qid} 已 {round_num - max_round} 轮无新增 Claim（枯竭）"

        # 条件 3：充分覆盖
        coverage = claim_graph.get_question_coverage(current_qid)
        if coverage > 0.8:
            authors = {c.author for c in claims if c.type.value != "question"}
            if len(authors) >= 2:
                return f"图谱终止：问题 {current_qid} 覆盖度 {coverage:.0%}，已有 {len(authors)} 位参与者讨论"

        return ""

    @property
    def last_directive(self) -> RoundDirective | None:
        """上一轮的指令（供其他组件查询当前状态）。"""
        return self._last_directive
