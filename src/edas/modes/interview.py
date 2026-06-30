"""Interview 模式 — 占位，待实现。"""
from edas.types import ActionDef, ModeState


class InterviewState(ModeState):
    topic_coverage: dict = {}
    memory: dict = {}


INTERVIEW_ACTIONS = [
    ActionDef(type="ask", description="提问", params_schema={"type": "object", "properties": {"question": {"type": "string"}}}),
    ActionDef(type="answer", description="回答", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
    ActionDef(type="redirect", description="转问他人", params_schema={"type": "object", "properties": {"target": {"type": "string"}}}),
    ActionDef(type="summarize", description="阶段性总结", params_schema={"type": "object"}),
    ActionDef(type="idle", description="不行动", params_schema={"type": "object", "properties": {}}),
]
