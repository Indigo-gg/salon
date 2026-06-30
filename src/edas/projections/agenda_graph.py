"""AgendaGraphProjection — 将 talk-graph 的 AgendaGraph 封装为 EDAS Projection。

议程图管理讨论的阶段、节点和探索策略。
从 EventStream 事件驱动状态更新。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from edas.projections.base import Projection
from edas.types import Event, ModeState

# 添加项目根目录到路径，以便导入现有模块
_project_root = str(Path(__file__).parent.parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from src.core.agenda_graph import AgendaGraph, AgendaNode, AgendaStage, ExplorationStrategy, NodeStatus


# ──────────────────────────────────────────────
# 类型化状态模型
# ──────────────────────────────────────────────

class AgendaNodeState(ModeState):
    """单个议程节点的状态快照。"""
    id: str
    question: str
    status: str  # undiscussed / active / covered / well_covered / parked
    parent_stage: str = ""
    dependencies: list[str] = []
    exploration_order: int = 0
    rounds_discussed: int = 0
    coverage_quality: str = "unknown"
    dynamically_added: bool = False


class AgendaStageState(ModeState):
    """单个议程阶段的状态快照。"""
    id: str
    label: str
    core_question: str
    nodes: list[str] = []


class AgendaGraphState(ModeState):
    """AgendaGraph 的类型化状态快照。"""
    topic: str
    core_question: str
    current_node_id: str | None = None
    exploration_strategy: str = "adaptive"
    stages: list[AgendaStageState] = []
    nodes: list[AgendaNodeState] = []
    coverage_summary: dict[str, float] = {}  # node_id -> coverage
    total_nodes: int = 0
    covered_nodes: int = 0
    undiscussed_nodes: int = 0


# ──────────────────────────────────────────────
# AgendaGraphProjection
# ──────────────────────────────────────────────

class AgendaGraphProjection(Projection):
    """将 AgendaGraph 封装为 EDAS Projection。

    迁移策略：
    - 内部持有 AgendaGraph 实例
    - _process_event() 将 Event 翻译为 AgendaGraph 操作
    - get_state() 从 AgendaGraph 提取类型化快照

    支持的事件类型：
    - speech: 发言事件，更新当前节点的讨论轮数
    - round_end: 轮次结束，检查节点状态流转
    - agenda_advance: 议程推进，切换到下一个节点
    - agenda_park: 搁置节点
    - agenda_unpark: 取消搁置节点
    - agenda_add_node: 动态添加节点
    """

    projection_id = "agenda_graph"

    def __init__(
        self,
        topic: str = "",
        core_question: str = "",
        stages: list[dict] | None = None,
        nodes: list[dict] | None = None,
        exploration_strategy: str = "adaptive",
        legacy_graph: AgendaGraph | None = None,
    ) -> None:
        super().__init__()

        if legacy_graph is not None:
            self._graph = legacy_graph
        else:
            self._graph = self._build_graph(topic, core_question, stages, nodes, exploration_strategy)

        # 统计信息
        self._speech_count: int = 0

    def _build_graph(
        self,
        topic: str,
        core_question: str,
        stages: list[dict] | None,
        nodes: list[dict] | None,
        exploration_strategy: str,
    ) -> AgendaGraph:
        """从配置构建 AgendaGraph。"""
        graph = AgendaGraph(
            topic=topic,
            core_question=core_question,
            exploration_strategy=ExplorationStrategy(exploration_strategy),
        )

        # 构建阶段
        if stages:
            for stage_data in stages:
                stage = AgendaStage(
                    id=stage_data["id"],
                    label=stage_data.get("label", ""),
                    core_question=stage_data.get("core_question", ""),
                )
                graph.stages.append(stage)

        # 构建节点
        if nodes:
            for node_data in nodes:
                node = AgendaNode(
                    id=node_data["id"],
                    question=node_data.get("question", ""),
                    status=NodeStatus(node_data.get("status", "undiscussed")),
                    parent_stage=node_data.get("parent_stage", ""),
                    dependencies=node_data.get("dependencies", []),
                    exploration_order=node_data.get("exploration_order", 0),
                )
                graph.nodes[node.id] = node

                # 将节点添加到对应阶段
                if node.parent_stage:
                    stage = next((s for s in graph.stages if s.id == node.parent_stage), None)
                    if stage and node.id not in stage.nodes:
                        stage.nodes.append(node.id)

        # 设置初始节点（第一个未讨论的节点）
        undiscussed = [n for n in graph.nodes.values() if n.status == NodeStatus.UNDISCUSSED]
        if undiscussed:
            first = min(undiscussed, key=lambda n: n.exploration_order)
            graph.advance_node(first.id)

        return graph

    # ── 事件处理 ───────────────────────────────

    def _process_event(self, event: Event) -> None:
        """将 Event 翻译为 AgendaGraph 操作。"""
        if event.type == "speech":
            self._handle_speech_event(event)
        elif event.type == "agenda_advance":
            self._handle_advance_event(event)
        elif event.type == "agenda_park":
            self._handle_park_event(event)
        elif event.type == "agenda_unpark":
            self._handle_unpark_event(event)
        elif event.type == "agenda_add_node":
            self._handle_add_node_event(event)

    def _on_event_side_effect(self, event: Event) -> None:
        """轮次结束时检查节点状态流转。回放时自动跳过。"""
        if event.type == "round_end":
            self._check_node_status_transitions()

    def _handle_speech_event(self, event: Event) -> None:
        """处理发言事件：更新当前节点的讨论轮数。"""
        self._speech_count += 1

        current_node = self._graph.get_current_node()
        if current_node:
            self._graph.increment_rounds(current_node.id)

            # 根据发言内容判断覆盖质量（简单启发式）
            content = event.payload.get("content", "")
            if len(content) > 100:  # 长发言可能更有深度
                self._graph.update_coverage(current_node.id, "deep")
            elif len(content) > 30:
                self._graph.update_coverage(current_node.id, "surface")

    def _handle_advance_event(self, event: Event) -> None:
        """处理议程推进事件：切换到下一个节点。"""
        next_node_id = event.payload.get("next_node_id")

        if next_node_id:
            # 显式指定下一个节点
            self._graph.advance_node(next_node_id)
        else:
            # 自动选择下一个节点
            next_node = self._graph.get_next_node()
            if next_node:
                self._graph.advance_node(next_node.id)

    def _handle_park_event(self, event: Event) -> None:
        """处理搁置节点事件。"""
        node_id = event.payload.get("node_id")
        if node_id:
            self._graph.park_node(node_id)

    def _handle_unpark_event(self, event: Event) -> None:
        """处理取消搁置节点事件。"""
        node_id = event.payload.get("node_id")
        if node_id:
            self._graph.unpark_node(node_id)

    def _handle_add_node_event(self, event: Event) -> None:
        """处理动态添加节点事件。"""
        payload = event.payload
        node = AgendaNode(
            id=payload.get("id", ""),
            question=payload.get("question", ""),
            status=NodeStatus(payload.get("status", "undiscussed")),
            parent_stage=payload.get("parent_stage", ""),
            dependencies=payload.get("dependencies", []),
            dynamically_added=True,
        )
        self._graph.add_node(node)

    def _check_node_status_transitions(self) -> None:
        """检查节点状态流转。

        规则：
        - ACTIVE 节点讨论轮数 >= 5 且覆盖度 >= 0.7 → WELL_COVERED
        - ACTIVE 节点讨论轮数 >= 3 且覆盖度 >= 0.3 → COVERED
        """
        current_node = self._graph.get_current_node()
        if not current_node:
            return

        if current_node.status == NodeStatus.ACTIVE:
            coverage = self._compute_node_coverage(current_node.id)
            if current_node.rounds_discussed >= 5 and coverage >= 0.7:
                current_node.status = NodeStatus.WELL_COVERED
                # 自动推进到下一个节点
                next_node = self._graph.get_next_node()
                if next_node:
                    self._graph.advance_node(next_node.id)
            elif current_node.rounds_discussed >= 3 and coverage >= 0.3:
                current_node.status = NodeStatus.COVERED

    def _compute_node_coverage(self, node_id: str) -> float:
        """计算节点的覆盖度（简化版）。"""
        node = self._graph.get_node(node_id)
        if not node:
            return 0.0

        # 简化计算：基于讨论轮数和覆盖质量
        rounds = node.rounds_discussed
        quality = node.coverage_quality

        quality_multiplier = {
            "deep": 1.0,
            "surface": 0.5,
            "token": 0.2,
            "unknown": 0.3,
        }.get(quality, 0.3)

        # 覆盖度 = min(1.0, 轮数 / 5) * 质量系数
        return min(1.0, rounds / 5.0) * quality_multiplier

    # ── 状态查询 ───────────────────────────────

    def get_state(self) -> AgendaGraphState:
        """从 AgendaGraph 提取类型化状态。"""
        # 转换阶段
        stages = [
            AgendaStageState(
                id=s.id,
                label=s.label,
                core_question=s.core_question,
                nodes=s.nodes,
            )
            for s in self._graph.stages
        ]

        # 转换节点
        nodes = []
        coverage_summary = {}
        covered_count = 0
        undiscussed_count = 0

        for node in self._graph.nodes.values():
            coverage = self._compute_node_coverage(node.id)
            coverage_summary[node.id] = coverage

            # 处理 status 可能是字符串或枚举的情况
            status_value = node.status.value if hasattr(node.status, 'value') else node.status

            nodes.append(AgendaNodeState(
                id=node.id,
                question=node.question,
                status=status_value,
                parent_stage=node.parent_stage,
                dependencies=node.dependencies,
                exploration_order=node.exploration_order,
                rounds_discussed=node.rounds_discussed,
                coverage_quality=node.coverage_quality,
                dynamically_added=node.dynamically_added,
            ))

            if node.status in (NodeStatus.COVERED, NodeStatus.WELL_COVERED):
                covered_count += 1
            elif node.status == NodeStatus.UNDISCUSSED:
                undiscussed_count += 1

        return AgendaGraphState(
            topic=self._graph.topic,
            core_question=self._graph.core_question,
            current_node_id=self._graph.current_node_id,
            exploration_strategy=self._graph.exploration_strategy.value,
            stages=stages,
            nodes=nodes,
            coverage_summary=coverage_summary,
            total_nodes=len(nodes),
            covered_nodes=covered_count,
            undiscussed_nodes=undiscussed_count,
        )

    def reset(self) -> None:
        """清空状态。"""
        self._graph = AgendaGraph(topic="", core_question="")
        self._speech_count = 0

    def load_snapshot(self, data: dict[str, Any]) -> None:
        """从快照恢复。"""
        if "topic" in data:
            self._graph = AgendaGraph.from_yaml(data.get("yaml", ""))
        else:
            self._graph = AgendaGraph(topic="", core_question="")

    # ── 直接访问（兼容旧代码）──────────────────

    @property
    def graph(self) -> AgendaGraph:
        """直接访问内部 AgendaGraph（仅用于桥接旧代码）。"""
        return self._graph

    # ── 工具方法 ───────────────────────────────

    def get_current_question(self) -> str | None:
        """获取当前焦点问题。"""
        current_node = self._graph.get_current_node()
        if current_node:
            return current_node.question
        return None

    def get_exploration_strategy(self) -> str:
        """获取探索策略。"""
        return self._graph.exploration_strategy.value

    def is_all_covered(self) -> bool:
        """检查是否所有节点都已覆盖。"""
        return all(
            n.status in (NodeStatus.COVERED, NodeStatus.WELL_COVERED, NodeStatus.PARKED)
            for n in self._graph.nodes.values()
        )

    def get_progress(self) -> float:
        """获取讨论进度（0-1）。"""
        if not self._graph.nodes:
            return 0.0
        covered = sum(
            1 for n in self._graph.nodes.values()
            if n.status in (NodeStatus.COVERED, NodeStatus.WELL_COVERED)
        )
        return covered / len(self._graph.nodes)
