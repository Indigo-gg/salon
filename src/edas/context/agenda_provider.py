"""AgendaProvider — 议程状态的 ContextProvider。

从 AgendaGraphProjection 读取议程状态，注入到 Agent 上下文。
"""
from __future__ import annotations

from edas.context.provider import ContextProvider
from edas.types import ModeState, estimate_tokens


class AgendaProvider(ContextProvider):
    """议程状态提供器。

    注入内容：
    - 核心问题
    - 当前焦点问题及覆盖度
    - 阶段概览
    - 讨论进度

    三级优雅降级：
    1. 完整议程状态（包含所有阶段和节点）
    2. 精简状态（只包含当前焦点和进度）
    3. 跳过（返回 None）
    """

    priority = 25

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        """注入议程状态。"""
        agenda = getattr(state, "agenda_graph", None)
        if agenda is None:
            return None

        # 优先级 1：完整议程状态
        full = self._format_full(agenda)
        if estimate_tokens(full) <= max_tokens:
            return full

        # 优先级 2：精简状态
        brief = self._format_brief(agenda)
        if estimate_tokens(brief) <= max_tokens:
            return brief

        # 实在放不下
        return None

    def _format_full(self, agenda) -> str:
        """完整议程状态。"""
        lines = []
        lines.append("## 议程状态")
        lines.append(f"核心问题：{agenda.core_question}")

        # 当前焦点
        if agenda.current_node_id:
            current_node = self._find_node(agenda, agenda.current_node_id)
            if current_node:
                lines.append(f"\n### 当前焦点")
                lines.append(f"问题：{current_node.question}")
                lines.append(f"覆盖度：{self._format_coverage(current_node.coverage_quality)}")
                lines.append(f"已讨论：{current_node.rounds_discussed} 轮")

        # 阶段概览
        if agenda.stages:
            lines.append(f"\n### 讨论阶段")
            for stage in agenda.stages:
                stage_status = self._compute_stage_status(agenda, stage)
                lines.append(f"- {stage.label}: {stage_status}")

        # 节点列表（只显示活跃和未讨论的）
        active_nodes = [
            n for n in agenda.nodes
            if n.status in ("active", "undiscussed")
        ]
        if active_nodes:
            lines.append(f"\n### 待讨论问题")
            for node in active_nodes[:5]:  # 最多显示 5 个
                status_icon = "🔵" if node.status == "active" else "⚪"
                lines.append(f"- {status_icon} {node.question}")

        # 进度
        progress = self._compute_progress(agenda)
        lines.append(f"\n讨论进度：{progress:.0%}")

        return "\n".join(lines)

    def _format_brief(self, agenda) -> str:
        """精简议程状态。"""
        lines = []
        lines.append(f"议程：{agenda.core_question}")

        # 当前焦点
        if agenda.current_node_id:
            current_node = self._find_node(agenda, agenda.current_node_id)
            if current_node:
                lines.append(f"焦点：{current_node.question}")

        # 进度
        progress = self._compute_progress(agenda)
        lines.append(f"进度：{progress:.0%}")

        return "\n".join(lines)

    def _find_node(self, agenda, node_id: str):
        """查找节点。"""
        for node in agenda.nodes:
            if node.id == node_id:
                return node
        return None

    def _format_coverage(self, quality: str) -> str:
        """格式化覆盖质量。"""
        return {
            "deep": "深度覆盖",
            "surface": "表面覆盖",
            "token": "初步提及",
            "unknown": "未知",
        }.get(quality, "未知")

    def _compute_stage_status(self, agenda, stage) -> str:
        """计算阶段状态。"""
        stage_nodes = [n for n in agenda.nodes if n.parent_stage == stage.id]
        if not stage_nodes:
            return "无节点"

        covered = sum(1 for n in stage_nodes if n.status in ("covered", "well_covered"))
        total = len(stage_nodes)

        if covered == total:
            return "✅ 已完成"
        elif covered > 0:
            return f"进行中 ({covered}/{total})"
        else:
            return f"未开始 ({total} 个问题)"

    def _compute_progress(self, agenda) -> float:
        """计算讨论进度。"""
        if not agenda.nodes:
            return 0.0

        covered = sum(
            1 for n in agenda.nodes
            if n.status in ("covered", "well_covered")
        )
        return covered / len(agenda.nodes)
