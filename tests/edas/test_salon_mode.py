"""Tests for edas.modes.salon — Salon 模式配置。"""
from edas.modes.salon import (
    SALON_ACTIONS,
    SalonState,
    SilenceRule,
    create_salon_action_space,
)
from edas.projections.claim_graph import ClaimGraphState
from edas.projections.memory import MemoryState
from edas.types import ActionConstraint, ConstraintKind


class TestSalonState:
    def test_create(self):
        state = SalonState(
            claim_graph=ClaimGraphState(nodes=[], novelty_score=0.5),
            memory=MemoryState(),
        )
        assert state.claim_graph.novelty_score == 0.5
        assert state.memory.recent_messages == []

    def test_frozen(self):
        state = SalonState(
            claim_graph=ClaimGraphState(nodes=[]),
            memory=MemoryState(),
        )
        import pytest
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            state.claim_graph = ClaimGraphState(nodes=[])


class TestSalonActions:
    def test_all_actions_defined(self):
        types = {a.type for a in SALON_ACTIONS}
        assert "propose_thesis" in types
        assert "rebuttal" in types
        assert "extend" in types
        assert "concede" in types
        assert "ignore" in types
        assert "idle" in types

    def test_actions_have_schemas(self):
        for action in SALON_ACTIONS:
            assert isinstance(action.params_schema, dict)
            assert "type" in action.params_schema


class TestSilenceRule:
    def test_does_not_block(self):
        rule = SilenceRule()
        from edas.types import ActionDef
        action = ActionDef(type="speak", description="", params_schema={})
        state = SalonState(
            claim_graph=ClaimGraphState(nodes=[]),
            memory=MemoryState(),
        )
        ok, _ = rule.check(action, "A", state)
        assert ok is True

    def test_kind_is_rule(self):
        rule = SilenceRule()
        assert rule.kind == ConstraintKind.RULE


class TestCreateSalonActionSpace:
    def test_creates_space(self):
        space = create_salon_action_space()
        assert len(space.actions) == 6
        assert len(space.constraints) == 1
        assert isinstance(space.constraints[0], SilenceRule)
