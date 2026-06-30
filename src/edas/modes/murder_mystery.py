"""Murder Mystery 模式 — 占位，待实现。"""
from edas.types import ActionDef, ModeState


class MurderMysteryState(ModeState):
    game: dict = {}
    suspicion: dict = {}
    clues: dict = {}
    memory: dict = {}


MURDER_MYSTERY_ACTIONS = [
    ActionDef(type="speak", description="公开发言", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
    ActionDef(type="whisper", description="与指定角色私聊", params_schema={"type": "object", "properties": {"target": {"type": "string"}, "content": {"type": "string"}}}),
    ActionDef(type="search_room", description="搜索当前房间", params_schema={"type": "object", "properties": {"target": {"type": "string"}}}),
    ActionDef(type="show_evidence", description="向众人展示证据", params_schema={"type": "object", "properties": {"evidence_id": {"type": "string"}}}),
    ActionDef(type="hide_evidence", description="隐藏身上证据", params_schema={"type": "object", "properties": {"evidence_id": {"type": "string"}}}),
    ActionDef(type="move_to", description="移动到另一个房间", params_schema={"type": "object", "properties": {"room": {"type": "string"}}}),
    ActionDef(type="accuse", description="指控凶手", params_schema={"type": "object", "properties": {"suspect": {"type": "string"}}}),
    ActionDef(type="idle", description="不行动", params_schema={"type": "object", "properties": {}}),
]
