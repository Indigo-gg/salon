"""议程图（Agenda Graph）——替代 DiscussionRoadmap + DimensionState。

设计原则：
- AgendaGraph 是纯数据结构 + 状态查询接口
- 不持有配置引用、不做切换判断（切换逻辑在 SessionController 中）
- 支持动态节点添加（讨论中涌现的问题）
- 支持三种探索策略：广度优先、深度优先、自适应
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

logger = logging.getLogger(__name__)


class NodeStatus(str, Enum):
    UNDISCUSSED = "undiscussed"    # 未开始
    ACTIVE = "active"              # 当前正在讨论
    COVERED = "covered"            # 已初步覆盖
    WELL_COVERED = "well_covered"  # 已充分讨论
    PARKED = "parked"              # 搁置（讨论中发现不相关）


class ExplorationStrategy(str, Enum):
    BREADTH_FIRST = "breadth"      # 广度优先：先覆盖所有问题的基础面
    DEPTH_FIRST = "depth"          # 深度优先：一个问题深挖到底
    ADAPTIVE = "adaptive"          # 自适应：根据讨论热度动态调整


@dataclass
class AgendaNode:
    """议程图中的一个问题节点。"""
    id: str
    question: str                              # 具体的、可回答的讨论焦点
    status: NodeStatus = NodeStatus.UNDISCUSSED
    parent_stage: str = ""                     # 所属阶段
    dependencies: list[str] = field(default_factory=list)  # 依赖的其他节点 ID
    exploration_order: int = 0                 # 探索优先级
    rounds_discussed: int = 0                  # 已讨论轮数
    coverage_quality: str = "unknown"          # deep/surface/token/ignored
    dynamically_added: bool = False            # 是否由讨论中涌现添加


@dataclass
class AgendaStage:
    """议程图中的一个阶段。"""
    id: str
    label: str                                 # 如 "定义边界"、"能力分析"
    core_question: str                         # 这个阶段要回答的核心问题
    nodes: list[str] = field(default_factory=list)  # 该阶段的节点 ID 列表


@dataclass
class AgendaGraph:
    """议程图——替代 DiscussionRoadmap + DimensionState。"""
    topic: str
    core_question: str                         # 整个讨论的核心问题
    stages: list[AgendaStage] = field(default_factory=list)
    nodes: dict[str, AgendaNode] = field(default_factory=dict)
    current_node_id: str | None = None
    exploration_strategy: ExplorationStrategy = ExplorationStrategy.ADAPTIVE

    # 动态节点上限
    MAX_DYNAMIC_NODES = 5

    def get_current_node(self) -> AgendaNode | None:
        """获取当前活跃节点。"""
        if self.current_node_id:
            return self.nodes.get(self.current_node_id)
        return None

    def get_node(self, node_id: str) -> AgendaNode | None:
        """按 ID 获取节点。"""
        return self.nodes.get(node_id)

    def get_dependencies(self, node_id: str) -> list[str]:
        """获取节点的依赖节点 ID 列表。"""
        node = self.nodes.get(node_id)
        if not node:
            return []
        return node.dependencies

    def add_node(self, node: AgendaNode) -> bool:
        """动态添加新节点（讨论中涌现的问题）。返回是否成功。"""
        dynamic_count = sum(1 for n in self.nodes.values() if n.dynamically_added)
        if dynamic_count >= self.MAX_DYNAMIC_NODES:
            logger.warning(f"[AgendaGraph] 动态节点已达上限 {self.MAX_DYNAMIC_NODES}，拒绝添加: {node.id}")
            return False
        self.nodes[node.id] = node
        if node.parent_stage:
            stage = next((s for s in self.stages if s.id == node.parent_stage), None)
            if stage and node.id not in stage.nodes:
                stage.nodes.append(node.id)
        logger.info(f"[AgendaGraph] 添加节点: {node.id} - {node.question}")
        return True

    def get_next_node(self) -> AgendaNode | None:
        """根据探索策略选择下一个要讨论的节点。"""
        candidates = [
            n for n in self.nodes.values()
            if n.status in (NodeStatus.UNDISCUSSED, NodeStatus.COVERED)
            and n.id != self.current_node_id
        ]
        if not candidates:
            return None

        if self.exploration_strategy == ExplorationStrategy.BREADTH_FIRST:
            undiscussed = [n for n in candidates if n.status == NodeStatus.UNDISCUSSED]
            if undiscussed:
                return min(undiscussed, key=lambda n: n.exploration_order)
            return min(candidates, key=lambda n: n.rounds_discussed)

        elif self.exploration_strategy == ExplorationStrategy.DEPTH_FIRST:
            current = self.get_current_node()
            if current:
                same_stage = [n for n in candidates if n.parent_stage == current.parent_stage]
                if same_stage:
                    return same_stage[0]
            return candidates[0]

        else:  # ADAPTIVE
            def _deps_satisfied(node: AgendaNode) -> bool:
                for dep_id in node.dependencies:
                    dep = self.nodes.get(dep_id)
                    if dep is None:
                        logger.warning(f"[AgendaGraph] 节点 {node.id} 的依赖 {dep_id} 不存在，跳过")
                        continue
                    if dep.status not in (NodeStatus.COVERED, NodeStatus.WELL_COVERED):
                        return False
                return True

            ready = [n for n in candidates if _deps_satisfied(n)]
            if ready:
                # 优先无依赖的节点（更基础），然后按 exploration_order
                return min(ready, key=lambda n: (len(n.dependencies), n.exploration_order))
            return min(candidates, key=lambda n: (len(n.dependencies), n.exploration_order))

    def advance_node(self, node_id: str) -> None:
        """推进到指定节点，更新状态。"""
        if self.current_node_id and self.current_node_id in self.nodes:
            old_node = self.nodes[self.current_node_id]
            if old_node.status == NodeStatus.ACTIVE:
                old_node.status = NodeStatus.COVERED
        self.current_node_id = node_id
        if node_id in self.nodes:
            self.nodes[node_id].status = NodeStatus.ACTIVE

    def increment_rounds(self, node_id: str) -> None:
        """增加节点的讨论轮数。"""
        if node_id in self.nodes:
            self.nodes[node_id].rounds_discussed += 1

    def update_coverage(self, node_id: str, quality: str) -> None:
        """更新节点的覆盖质量。"""
        if node_id in self.nodes:
            self.nodes[node_id].coverage_quality = quality

    def park_node(self, node_id: str) -> bool:
        """搁置节点。不允许搁置当前活跃节点。"""
        if node_id == self.current_node_id:
            logger.warning(f"[AgendaGraph] 不允许搁置当前活跃节点: {node_id}")
            return False
        if node_id in self.nodes:
            self.nodes[node_id].status = NodeStatus.PARKED
            return True
        return False

    def unpark_node(self, node_id: str) -> bool:
        """取消搁置节点。"""
        if node_id in self.nodes and self.nodes[node_id].status == NodeStatus.PARKED:
            self.nodes[node_id].status = NodeStatus.UNDISCUSSED
            return True
        return False

    def to_yaml(self) -> str:
        """导出为 YAML，用于白板和调试。"""
        import yaml
        data = {
            "topic": self.topic,
            "core_question": self.core_question,
            "current_node": self.current_node_id,
            "exploration_strategy": self.exploration_strategy.value,
            "stages": [],
        }
        for stage in self.stages:
            stage_data = {
                "id": stage.id,
                "label": stage.label,
                "core_question": stage.core_question,
                "nodes": [],
            }
            for node_id in stage.nodes:
                node = self.nodes.get(node_id)
                if node:
                    stage_data["nodes"].append({
                        "id": node.id,
                        "question": node.question,
                        "status": node.status.value,
                        "rounds": node.rounds_discussed,
                        "coverage": node.coverage_quality,
                    })
            data["stages"].append(stage_data)
        return yaml.dump(data, allow_unicode=True, default_flow_style=False)

    @classmethod
    def from_yaml(cls, yaml_text: str) -> AgendaGraph:
        """从 YAML 文本反序列化为 AgendaGraph。"""
        import yaml
        data = yaml.safe_load(yaml_text)
        if not isinstance(data, dict):
            raise ValueError("Invalid YAML: expected a dict at top level")

        graph = cls(
            topic=data.get("topic", ""),
            core_question=data.get("core_question", ""),
            current_node_id=data.get("current_node"),
            exploration_strategy=ExplorationStrategy(data.get("exploration_strategy", "adaptive")),
        )

        # 重建节点
        for stage_data in data.get("stages", []):
            stage = AgendaStage(
                id=stage_data["id"],
                label=stage_data.get("label", ""),
                core_question=stage_data.get("core_question", ""),
            )
            for node_data in stage_data.get("nodes", []):
                node = AgendaNode(
                    id=node_data["id"],
                    question=node_data.get("question", ""),
                    status=NodeStatus(node_data.get("status", "undiscussed")),
                    rounds_discussed=node_data.get("rounds", 0),
                    coverage_quality=node_data.get("coverage", "unknown"),
                    parent_stage=stage.id,
                )
                graph.nodes[node.id] = node
                stage.nodes.append(node.id)
            graph.stages.append(stage)

        return graph

    def save_to_file(self, path: str) -> None:
        """将议程图保存为 YAML 文件。"""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.to_yaml(), encoding="utf-8")

    @classmethod
    def load_from_file(cls, path: str) -> AgendaGraph | None:
        """从 YAML 文件加载议程图。返回 None 如果文件不存在或解析失败。"""
        p = Path(path)
        if not p.exists():
            return None
        try:
            return cls.from_yaml(p.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"[AgendaGraph] Failed to load from {path}: {e}")
            return None

    def get_all_questions(self) -> list[str]:
        """获取所有节点的问题文本列表。"""
        return [n.question for n in self.nodes.values()]

    def get_status_summary(self) -> str:
        """返回状态摘要，用于调试。"""
        counts = {}
        for n in self.nodes.values():
            counts[n.status.value] = counts.get(n.status.value, 0) + 1
        parts = [f"{k}={v}" for k, v in counts.items()]
        return f"AgendaGraph({', '.join(parts)}, current={self.current_node_id})"
