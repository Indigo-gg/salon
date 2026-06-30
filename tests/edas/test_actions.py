"""Tests for edas.actions — ActionSpace + ActionConstraint。"""
import pytest

from edas.actions import ActionSpace
from edas.types import (
    ActionConstraint,
    ActionDef,
    ConstraintKind,
    ModeState,
    Precondition,
    PreconditionRegistry,
)


# ── 测试辅助 ───────────────────────────────────

class TestState(ModeState):
    alive: bool = True
    room: str | None = "书房"
    inventory: list[str] = []


def make_action(**kwargs) -> ActionDef:
    defaults = dict(type="speak", description="发言", params_schema={"type": "object"})
    defaults.update(kwargs)
    return ActionDef(**defaults)


# ── Precondition 约束 ──────────────────────────

class AliveConstraint(ActionConstraint):
    """测试用：角色必须存活。"""
    @property
    def kind(self):
        return ConstraintKind.PRECONDITION

    def check(self, action, agent_id, state):
        if not state.alive:
            return False, "死亡角色不能行动"
        return True, ""


class InRoomConstraint(ActionConstraint):
    """测试用：角色必须在房间内。"""
    def check(self, action, agent_id, state):
        if state.room is None:
            return False, "不在任何房间内"
        return True, ""


# ── Rule 约束 ──────────────────────────────────

class OnlySpeakWhenDead(ActionConstraint):
    """测试用：死亡角色只能 idle。"""
    @property
    def kind(self):
        return ConstraintKind.RULE

    def check(self, action, agent_id, state):
        if not state.alive and action.type != "idle":
            return False, "死亡角色只能 idle"
        return True, ""


# ── 测试 ───────────────────────────────────────

class TestActionSpaceGetAvailable:
    def test_no_constraints_returns_all(self):
        actions = [make_action(type="speak"), make_action(type="idle")]
        space = ActionSpace(actions)
        available = space.get_available("A", TestState())
        assert len(available) == 2

    def test_precondition_filters(self):
        actions = [make_action(type="search_room")]
        space = ActionSpace(actions, constraints=[AliveConstraint()])

        alive_state = TestState(alive=True)
        dead_state = TestState(alive=False)

        assert len(space.get_available("A", alive_state)) == 1
        assert len(space.get_available("A", dead_state)) == 0

    def test_rule_filters(self):
        actions = [make_action(type="speak"), make_action(type="idle")]
        space = ActionSpace(actions, constraints=[OnlySpeakWhenDead()])

        dead_state = TestState(alive=False)
        available = space.get_available("A", dead_state)
        assert len(available) == 1
        assert available[0].type == "idle"

    def test_multiple_constraints_all_must_pass(self):
        actions = [make_action(type="search_room")]
        space = ActionSpace(actions, constraints=[AliveConstraint(), InRoomConstraint()])

        # 存活但在房间外
        state = TestState(alive=True, room=None)
        assert len(space.get_available("A", state)) == 0

        # 存活且在房间内
        state = TestState(alive=True, room="书房")
        assert len(space.get_available("A", state)) == 1

    def test_action_preconditions_via_registry(self):
        """ActionDef 自带的 preconditions 也参与过滤。"""
        @PreconditionRegistry.register("has_key")
        def check(aid, state):
            return "key" in state.inventory

        action = make_action(
            type="open_door",
            preconditions=[Precondition(check_name="has_key", reason="需要钥匙")],
        )
        space = ActionSpace([action])

        with_key = TestState(inventory=["key"])
        without_key = TestState(inventory=[])

        assert len(space.get_available("A", with_key)) == 1
        assert len(space.get_available("A", without_key)) == 0

        PreconditionRegistry.clear()

    def test_no_idle_injection(self):
        """ActionSpace 不再强制注入 idle 兜底。"""
        actions = [make_action(type="speak")]
        space = ActionSpace(actions, constraints=[OnlySpeakWhenDead()])
        dead_state = TestState(alive=False)
        available = space.get_available("A", dead_state)
        # speak 被 Rule 拦截，且没有 idle 定义
        assert len(available) == 0

    def test_idle_defined_in_actions_is_available(self):
        """如果 actions 列表中定义了 idle，它应该可用。"""
        actions = [make_action(type="speak"), make_action(type="idle")]
        space = ActionSpace(actions, constraints=[OnlySpeakWhenDead()])
        dead_state = TestState(alive=False)
        available = space.get_available("A", dead_state)
        assert len(available) == 1
        assert available[0].type == "idle"


class TestActionSpaceToLlmSchema:
    def test_basic_schema(self):
        actions = [make_action(type="speak"), make_action(type="idle")]
        space = ActionSpace(actions)
        available = space.get_available("A", TestState())
        schema = space.to_llm_schema(available)

        assert schema["type"] == "function"
        assert "select_action" in schema["function"]["name"]
        enum_values = schema["function"]["parameters"]["properties"]["action"]["enum"]
        assert "speak" in enum_values
        assert "idle" in enum_values

    def test_dynamic_params_schema(self):
        """params_schema 为 Callable 时，基于 state 动态生成。"""
        def search_schema(state: ModeState) -> dict:
            return {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": state.inventory,  # 动态：当前物品列表
                    }
                },
            }

        action = ActionDef(
            type="search",
            description="搜索",
            params_schema=search_schema,
        )
        space = ActionSpace([action])
        state = TestState(inventory=["shelf", "desk"])
        available = space.get_available("A", state)
        schema = space.to_llm_schema(available, state=state)

        # 动态 schema 应该包含当前 inventory
        defs = schema["function"]["parameters"]["$defs"]
        assert "search" in defs
        target_enum = defs["search"]["properties"]["target"]["enum"]
        assert "shelf" in target_enum
        assert "desk" in target_enum

    def test_empty_available(self):
        space = ActionSpace([])
        schema = space.to_llm_schema([])
        enum_values = schema["function"]["parameters"]["properties"]["action"]["enum"]
        assert enum_values == []
