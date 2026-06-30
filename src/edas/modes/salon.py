"""Salon 模式 — 论证博弈。

定义 SalonState、Salon 动作集、Salon 约束。
整合图规划逻辑（AgendaGraph + ClaimGraph）。
"""
from __future__ import annotations

from edas.actions import ActionSpace
from edas.projections.agenda_graph import AgendaGraphState
from edas.projections.claim_graph import ClaimGraphState
from edas.projections.memory import MemoryState
from edas.types import (
    ActionConstraint,
    ActionDef,
    ConstraintKind,
    ModeState,
    Precondition,
)


# ── 状态聚合 ───────────────────────────────────

class SalonState(ModeState):
    """Salon 模式的状态聚合。

    整合了议程图（AgendaGraph）和论点图谱（ClaimGraph）的状态。
    """
    claim_graph: ClaimGraphState
    agenda_graph: AgendaGraphState | None = None  # 可选：议程图
    memory: MemoryState


# ── 动作定义 ───────────────────────────────────

SALON_ACTIONS = [
    ActionDef(
        type="propose_thesis",
        description="提出明确立场或新论点",
        params_schema={
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "论点内容"},
                "evidence": {"type": "array", "items": {"type": "string"}, "description": "支撑论据"},
            },
            "required": ["content"],
        },
    ),
    ActionDef(
        type="rebuttal",
        description="反驳他人论点",
        params_schema={
            "type": "object",
            "properties": {
                "target_claim_id": {"type": "string", "description": "要反驳的论点 ID"},
                "content": {"type": "string", "description": "反驳内容"},
                "evidence": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["target_claim_id", "content"],
        },
    ),
    ActionDef(
        type="extend",
        description="在他人基础上推进或扩展论点",
        params_schema={
            "type": "object",
            "properties": {
                "target_claim_id": {"type": "string", "description": "要扩展的论点 ID"},
                "content": {"type": "string", "description": "扩展内容"},
            },
            "required": ["target_claim_id", "content"],
        },
    ),
    ActionDef(
        type="concede",
        description="承认对方有理，放弃自己的主张",
        params_schema={
            "type": "object",
            "properties": {
                "target_claim_id": {"type": "string", "description": "承认的论点 ID"},
                "content": {"type": "string", "description": "让步说明"},
            },
            "required": ["target_claim_id", "content"],
        },
    ),
    ActionDef(
        type="ignore",
        description="本轮不参与该话题（需说明理由）",
        params_schema={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "忽略理由"},
            },
            "required": ["reason"],
        },
    ),
    ActionDef(
        type="idle",
        description="完全不发言",
        params_schema={"type": "object", "properties": {}},
    ),
]


# ── 约束 ───────────────────────────────────────

class SilenceRule(ActionConstraint):
    """沉默保护：沉默 ≥3 轮的 Agent 在 Scheduler 层已标记红线。

    此 Rule 不拦截动作，仅用于调试日志和统计。
    实际的沉默保护由 PressureScheduler 的红线机制处理。
    """

    @property
    def kind(self) -> ConstraintKind:
        return ConstraintKind.RULE

    def check(self, action: ActionDef, agent_id: str, state: ModeState) -> tuple[bool, str]:
        # 不拦截任何动作，由 Scheduler 处理
        return True, ""


# ── 工厂函数 ───────────────────────────────────

def create_salon_action_space() -> ActionSpace:
    """创建 Salon 模式的 ActionSpace。"""
    return ActionSpace(
        actions=SALON_ACTIONS,
        constraints=[SilenceRule()],
    )
