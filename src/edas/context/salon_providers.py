"""Salon 模式的 ContextProvider 实现。

从现有 ContextManager 和 ClaimInjectionRouter 提取逻辑。
每个 Provider 负责一块上下文信息，支持优雅降级。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from edas.context.provider import ContextProvider
from edas.types import ModeState, estimate_tokens

_project_root = str(Path(__file__).parent.parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

if TYPE_CHECKING:
    from src.agents.base import BaseAgent


class SystemRuleProvider(ContextProvider):
    """系统规则注入。优先级最高。"""
    priority = 0

    def __init__(self, rules_text: str = ""):
        self._rules = rules_text

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        if not self._rules:
            return None
        if estimate_tokens(self._rules) <= max_tokens:
            return self._rules
        # 截断到预算
        return self._rules[:max_tokens * 2]  # 粗略：1 token ≈ 2 字符


class SoulProvider(ContextProvider):
    """Agent 人格注入。"""
    priority = 10

    def __init__(self, agents: dict[str, 'BaseAgent'] | None = None):
        self._agents = agents or {}

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        agent = self._agents.get(agent_id)
        if agent is None:
            return None
        text = agent.get_system_prompt()
        if estimate_tokens(text) <= max_tokens:
            return text
        # 截断
        return text[:max_tokens * 2]


class TopologyProvider(ContextProvider):
    """ClaimGraph 拓扑摘要注入。

    三级优雅降级：
    1. 完整图谱（包含所有节点、关系和压力提示）
    2. 局部图谱（只返回与 agent_id 直接相关的 1 度节点）
    3. ID 列表（只返回节点 ID）
    4. 跳过（返回 None）

    增强功能：
    - 压力提示：高亮当前 Agent 必须回应的挑战
    - 问题节点：按问题节点组织论点
    - 行为警告：显示待处理事项
    """
    priority = 20

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        cg = getattr(state, "claim_graph", None)
        if cg is None:
            return None

        nodes = getattr(cg, "nodes", [])
        if not nodes:
            return None

        # 优先级 1：完整拓扑（包含压力提示）
        full = self._format_full(cg, agent_id)
        if estimate_tokens(full) <= max_tokens:
            return full

        # 优先级 2：与 agent_id 相关的 1 度节点
        local = self._format_local(cg, agent_id)
        if estimate_tokens(local) <= max_tokens:
            return local

        # 优先级 3：只返回节点 ID 列表
        ids = self._format_ids(cg)
        if estimate_tokens(ids) <= max_tokens:
            return ids

        # 实在放不下
        return None

    def _format_full(self, cg_state, agent_id: str = "") -> str:
        """完整拓扑摘要，包含压力提示。"""
        lines = []

        # 问题节点概览
        question_nodes = [n for n in cg_state.nodes if n.type == "QUESTION"]
        if question_nodes:
            lines.append("## 讨论问题")
            for q in question_nodes:
                coverage = getattr(q, "coverage", 0)
                lines.append(f"- {q.id} [{q.status}] 覆盖度:{coverage:.0%} — {q.content}")

        # 按问题分组展示论点
        active_claims = [
            n for n in cg_state.nodes
            if n.type != "QUESTION" and n.status in ("ACTIVE", "UNCHALLENGED", "CHALLENGED", "CONSENSUS")
        ]

        # 如果没有活跃论点，显示所有节点
        if not active_claims:
            active_claims = [n for n in cg_state.nodes if n.type != "QUESTION"]

        if active_claims:
            lines.append("\n## 论点拓扑")
            current_qid = ""
            for claim in active_claims[:15]:  # 最多显示 15 个
                # 按问题分组
                if claim.question_id and claim.question_id != current_qid:
                    current_qid = claim.question_id
                    q = next((n for n in cg_state.nodes if n.id == current_qid), None)
                    if q:
                        lines.append(f"\n### {q.content[:30]}")

                # 构建标签
                tags = [claim.status]
                tag_str = ", ".join(tags)

                # 压力提示
                pressure_marker = ""
                if agent_id and claim.author == agent_id and claim.status == "CHALLENGED":
                    pressure_marker = " ⚠️ 你必须回应"

                prefix = f"- [{tag_str}]"
                if claim.responds_to:
                    prefix += f" (回应 {claim.responds_to})"

                lines.append(f"{prefix} {claim.content} — {claim.author}{pressure_marker}")

        # 焦点问题
        if cg_state.focus_question:
            lines.append(f"\n焦点问题：{cg_state.focus_question}")

        # 行为警告
        warnings = self._get_behavior_warnings(cg_state, agent_id)
        if warnings:
            lines.append("\n## 待处理事项")
            for w in warnings:
                lines.append(f"- {w}")

        return "\n".join(lines) if lines else None

    def _format_local(self, cg_state, agent_id: str) -> str:
        """与 agent_id 相关的局部拓扑。"""
        related_ids = set()
        for node in cg_state.nodes:
            if node.author == agent_id or node.responds_to:
                related_ids.add(node.id)
                if node.responds_to:
                    related_ids.add(node.responds_to)

        lines = [f"## 与 {agent_id} 相关的论点"]
        for node in cg_state.nodes:
            if node.id in related_ids:
                pressure_marker = ""
                if node.author == agent_id and node.status == "CHALLENGED":
                    pressure_marker = " ⚠️ 必须回应"
                lines.append(f"- [{node.status}] {node.content}{pressure_marker}")
        return "\n".join(lines)

    def _format_ids(self, cg_state) -> str:
        """只返回节点 ID 列表。"""
        ids = [f"{n.id}({n.status})" for n in cg_state.nodes]
        return f"论点节点：{', '.join(ids)}"

    def _get_behavior_warnings(self, cg_state, agent_id: str) -> list[str]:
        """获取行为警告。"""
        warnings = []

        # 未回应挑战
        pressure = getattr(cg_state, "unresponded_pressure", {})
        agent_pressure = pressure.get(agent_id, [])
        if agent_pressure:
            warnings.append(f"你有 {len(agent_pressure)} 项论点被挑战后未回应")

        # 被自动放弃的 Claim
        abandoned = [
            n for n in cg_state.nodes
            if n.author == agent_id and n.status == "ABANDONED"
        ]
        if abandoned:
            warnings.append(f"你有 {len(abandoned)} 项论点因多轮未回应挑战已被标记为放弃")

        return warnings


class PressureProvider(ContextProvider):
    """未回应挑战注入。只返回当前 Agent 的压力。"""
    priority = 30

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        cg = getattr(state, "claim_graph", None)
        if cg is None:
            return None

        pressure = getattr(cg, "unresponded_pressure", {})
        agent_pressure = pressure.get(agent_id, [])
        if not agent_pressure:
            return None

        lines = [f"## 你需要回应的挑战 ({len(agent_pressure)} 个)"]
        nodes = {n.id: n for n in getattr(cg, "nodes", [])}
        for claim_id in agent_pressure[:3]:  # 最多显示 3 个
            node = nodes.get(claim_id)
            if node:
                lines.append(f"- {node.content} (来自 {node.author})")

        text = "\n".join(lines)
        if estimate_tokens(text) <= max_tokens:
            return text
        return None


class MemoryProvider(ContextProvider):
    """三层记忆摘要注入。"""
    priority = 40

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        mem = getattr(state, "memory", None)
        if mem is None:
            return None

        sections = []

        # 摘要层
        summaries = getattr(mem, "summaries", [])
        if summaries:
            summary_text = "## 历史摘要\n" + "\n".join(
                s.get("text", str(s)) for s in summaries[-3:]
            )
            sections.append(summary_text)

        # 近期消息层
        recent = getattr(mem, "recent_messages", [])
        if recent:
            recent_lines = []
            for m in recent[-6:]:  # 最近 6 条
                recent_lines.append(f"[{m.get('agent_id', '?')}] {m.get('content', '')[:100]}")
            sections.append("## 近期对话\n" + "\n".join(recent_lines))

        if not sections:
            return None

        text = "\n\n".join(sections)
        if estimate_tokens(text) <= max_tokens:
            return text

        # 降级：只返回摘要
        if summaries:
            summary_text = "## 历史摘要\n" + "\n".join(
                s.get("text", str(s)) for s in summaries[-2:]
            )
            if estimate_tokens(summary_text) <= max_tokens:
                return summary_text

        return None
