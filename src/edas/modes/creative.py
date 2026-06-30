"""Creative 模式 — 占位，待实现。"""
from edas.types import ActionDef, ModeState


class CreativeState(ModeState):
    story_canvas: dict = {}
    memory: dict = {}


CREATIVE_ACTIONS = [
    ActionDef(type="propose_element", description="提出新元素", params_schema={"type": "object", "properties": {"element_type": {"type": "string"}, "content": {"type": "string"}}}),
    ActionDef(type="modify_element", description="修改已有元素", params_schema={"type": "object", "properties": {"element_id": {"type": "string"}, "changes": {"type": "string"}}}),
    ActionDef(type="approve", description="批准元素", params_schema={"type": "object", "properties": {"element_id": {"type": "string"}}}),
    ActionDef(type="reject", description="拒绝元素", params_schema={"type": "object", "properties": {"element_id": {"type": "string"}, "reason": {"type": "string"}}}),
    ActionDef(type="connect", description="建立元素间关系", params_schema={"type": "object", "properties": {"from_id": {"type": "string"}, "to_id": {"type": "string"}, "relation": {"type": "string"}}}),
    ActionDef(type="idle", description="不行动", params_schema={"type": "object", "properties": {}}),
]
