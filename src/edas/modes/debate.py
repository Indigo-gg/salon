"""Debate 模式 — 占位，待实现。"""
from edas.types import ActionDef, ModeState


class DebateState(ModeState):
    claim_graph: dict = {}
    score_board: dict = {}
    memory: dict = {}


DEBATE_ACTIONS = [
    ActionDef(type="state_argument", description="陈述论点", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
    ActionDef(type="cross_examine", description="质询对方", params_schema={"type": "object", "properties": {"target": {"type": "string"}, "question": {"type": "string"}}}),
    ActionDef(type="rebuttal", description="反驳", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
    ActionDef(type="summarize", description="总结陈词", params_schema={"type": "object"}),
    ActionDef(type="idle", description="不行动", params_schema={"type": "object", "properties": {}}),
]
