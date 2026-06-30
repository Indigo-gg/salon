"""Tests for edas.types — 核心类型定义。"""
import pytest
from pydantic import ValidationError

from edas.types import (
    ActionConstraint,
    ActionDef,
    ConstraintKind,
    Event,
    EventFilter,
    ModeState,
    Precondition,
    PreconditionRegistry,
    PriorityResult,
    Snapshot,
    estimate_tokens,
    generate_event_id,
    now_iso,
)


# ── Event ──────────────────────────────────────

class TestEvent:
    def test_create_minimal(self):
        e = Event(type="speech", agent_id="A")
        assert e.type == "speech"
        assert e.agent_id == "A"
        assert e.schema_version == 1
        assert e.visible_to == ["*"]

    def test_frozen_rejects_mutation(self):
        e = Event(type="speech", agent_id="A")
        with pytest.raises(ValidationError):
            e.type = "changed"

    def test_serialization_roundtrip(self):
        e = Event(type="action", agent_id="B", payload={"target": "shelf"})
        data = e.model_dump()
        e2 = Event(**data)
        assert e2.type == e.type
        assert e2.payload == {"target": "shelf"}

    def test_schema_version_default(self):
        e = Event(type="test")
        assert e.schema_version == 1

    def test_schema_version_custom(self):
        e = Event(type="test", schema_version=2)
        assert e.schema_version == 2


# ── EventFilter ────────────────────────────────

class TestEventFilter:
    def test_create(self):
        f = EventFilter(types=["speech"], agent_id="A")
        assert f.types == ["speech"]
        assert f.agent_id == "A"

    def test_defaults_none(self):
        f = EventFilter()
        assert f.types is None
        assert f.agent_id is None


# ── Snapshot ───────────────────────────────────

class TestSnapshot:
    def test_create(self):
        s = Snapshot(projection_id="test", state={"k": 1}, round=5, event_id="e5")
        assert s.projection_id == "test"
        assert s.state == {"k": 1}
        assert s.round == 5


# ── ModeState ──────────────────────────────────

class TestModeState:
    def test_frozen_rejects_field_assignment(self):
        class MyState(ModeState):
            name: str = "test"

        s = MyState()
        with pytest.raises(ValidationError):
            s.name = "changed"

    def test_subclass_fields_accessible(self):
        class SalonState(ModeState):
            novelty: float = 0.5
            focus: str | None = None

        s = SalonState(focus="自由意志")
        assert s.novelty == 0.5
        assert s.focus == "自由意志"

    def test_model_dump(self):
        class MyState(ModeState):
            x: int = 1

        s = MyState()
        assert s.model_dump() == {"x": 1}


# ── ActionDef ──────────────────────────────────

class TestActionDef:
    def test_create_basic(self):
        a = ActionDef(type="speak", description="发言", params_schema={"type": "object"})
        assert a.type == "speak"
        assert a.preconditions == []

    def test_create_with_preconditions(self):
        a = ActionDef(
            type="search",
            description="搜索",
            params_schema={"type": "object"},
            preconditions=[Precondition(check_name="alive", reason="死亡不能搜索")],
        )
        assert len(a.preconditions) == 1
        assert a.preconditions[0].check_name == "alive"

    def test_check_preconditions_pass(self):
        @PreconditionRegistry.register("always_true")
        def check(aid, state):
            return True

        a = ActionDef(
            type="search", description="", params_schema={},
            preconditions=[Precondition(check_name="always_true", reason="")],
        )
        ok, reason = a.check_preconditions("A", ModeState(), PreconditionRegistry)
        assert ok is True
        assert reason is None

        PreconditionRegistry.clear()

    def test_check_preconditions_fail(self):
        @PreconditionRegistry.register("always_false")
        def check(aid, state):
            return False

        a = ActionDef(
            type="search", description="", params_schema={},
            preconditions=[Precondition(check_name="always_false", reason="条件不满足")],
        )
        ok, reason = a.check_preconditions("A", ModeState(), PreconditionRegistry)
        assert ok is False
        assert reason == "条件不满足"

        PreconditionRegistry.clear()


# ── ActionConstraint ───────────────────────────

class TestActionConstraint:
    def test_subclass(self):
        class AliveConstraint(ActionConstraint):
            def check(self, action, agent_id, state):
                return True, ""

        c = AliveConstraint()
        assert c.kind == ConstraintKind.PRECONDITION
        ok, _ = c.check(ActionDef(type="x", description="", params_schema={}), "A", ModeState())
        assert ok is True

    def test_rule_kind(self):
        class SilenceRule(ActionConstraint):
            @property
            def kind(self):
                return ConstraintKind.RULE

            def check(self, action, agent_id, state):
                return True, ""

        r = SilenceRule()
        assert r.kind == ConstraintKind.RULE


# ── PreconditionRegistry ──────────────────────

class TestPreconditionRegistry:
    def setup_method(self):
        PreconditionRegistry.clear()

    def test_register_and_get(self):
        @PreconditionRegistry.register("alive")
        def check(aid, state):
            return True

        assert PreconditionRegistry.get("alive") is not None

    def test_get_unknown_raises(self):
        with pytest.raises(KeyError, match="not registered"):
            PreconditionRegistry.get("nonexistent")

    def test_clear(self):
        @PreconditionRegistry.register("test")
        def check(aid, state):
            return True

        PreconditionRegistry.clear()
        with pytest.raises(KeyError):
            PreconditionRegistry.get("test")


# ── PriorityResult ─────────────────────────────

class TestPriorityResult:
    def test_create(self):
        r = PriorityResult(ranked_ids=["A", "B"], scores={"A": 10.0, "B": 5.0})
        assert r.ranked_ids == ["A", "B"]
        assert r.skip_ids == []


# ── 工具函数 ────────────────────────────────────

class TestUtilities:
    def test_generate_event_id_unique(self):
        ids = {generate_event_id() for _ in range(100)}
        assert len(ids) == 100

    def test_now_iso_format(self):
        ts = now_iso()
        assert "T" in ts
        assert "+" in ts or "Z" in ts or ts.endswith("+00:00")

    def test_estimate_tokens(self):
        assert estimate_tokens("") == 0
        assert estimate_tokens("hello world") > 0
        assert estimate_tokens("你好世界") > 0
        # 中文应该比同等长度英文估算出更多 token
        assert estimate_tokens("一" * 10) > estimate_tokens("a" * 10)
