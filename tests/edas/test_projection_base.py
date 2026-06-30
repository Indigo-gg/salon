"""Tests for edas.projections.base — Projection ABC。"""
import pytest

from edas.projections.base import Projection
from edas.types import Event, ModeState


# ── 测试用具象子类 ─────────────────────────────

class CounterState(ModeState):
    count: int = 0
    types_seen: list[str] = []


class ConcreteProjection(Projection):
    """测试用 Projection：统计事件数量和类型。"""
    projection_id = "test_counter"

    def __init__(self):
        super().__init__()
        self.count = 0
        self.types_seen: list[str] = []
        self.side_effect_count = 0

    def _process_event(self, event: Event) -> None:
        self.count += 1
        if event.type not in self.types_seen:
            self.types_seen.append(event.type)

    def _on_event_side_effect(self, event: Event) -> None:
        self.side_effect_count += 1

    def get_state(self) -> CounterState:
        return CounterState(count=self.count, types_seen=list(self.types_seen))

    def reset(self) -> None:
        self.count = 0
        self.types_seen.clear()
        self.side_effect_count = 0


class SnapshotProjection(Projection):
    """测试用 Projection：支持 Snapshot。"""
    projection_id = "test_snapshot"

    def __init__(self):
        super().__init__()
        self.data: dict = {}

    def _process_event(self, event: Event) -> None:
        if event.type == "set":
            self.data.update(event.payload)

    def get_state(self) -> ModeState:
        class S(ModeState):
            data: dict = {}
        return S(data=dict(self.data))

    def reset(self) -> None:
        self.data.clear()

    def load_snapshot(self, data: dict) -> None:
        self.data = dict(data.get("data", {}))


def make_event(**kwargs) -> Event:
    defaults = dict(type="speech", agent_id="A", payload={}, visible_to=["*"])
    defaults.update(kwargs)
    return Event(**defaults)


# ── 测试 ───────────────────────────────────────

class TestProcessEvent:
    def test_always_called(self):
        proj = ConcreteProjection()
        e = make_event(type="speech")
        proj.on_event(e)
        assert proj.count == 1
        assert "speech" in proj.types_seen

    def test_called_during_replay(self):
        proj = ConcreteProjection()
        e = make_event(type="action")
        with proj.replay_guard():
            proj.on_event(e)
        assert proj.count == 1
        assert "action" in proj.types_seen

    def test_multiple_events(self):
        proj = ConcreteProjection()
        proj.on_event(make_event(type="a"))
        proj.on_event(make_event(type="b"))
        proj.on_event(make_event(type="a"))
        assert proj.count == 3
        assert set(proj.types_seen) == {"a", "b"}


class TestSideEffect:
    def test_called_outside_replay(self):
        proj = ConcreteProjection()
        proj.on_event(make_event())
        assert proj.side_effect_count == 1

    def test_skipped_during_replay(self):
        proj = ConcreteProjection()
        with proj.replay_guard():
            proj.on_event(make_event())
        assert proj.side_effect_count == 0
        # 但 _process_event 仍然执行了
        assert proj.count == 1

    def test_resumes_after_replay_guard(self):
        proj = ConcreteProjection()
        with proj.replay_guard():
            proj.on_event(make_event())
        proj.on_event(make_event())
        assert proj.side_effect_count == 1  # 只有第二次触发了副作用

    def test_nested_replay_guards(self):
        proj = ConcreteProjection()
        with proj.replay_guard():
            proj.on_event(make_event())
            with proj.replay_guard():
                proj.on_event(make_event())
            # 内层结束后外层仍然禁用
            proj.on_event(make_event())
        assert proj.side_effect_count == 0
        assert proj.count == 3


class TestGetState:
    def test_returns_mode_state(self):
        proj = ConcreteProjection()
        state = proj.get_state()
        assert isinstance(state, ModeState)

    def test_returns_copy(self):
        proj = ConcreteProjection()
        proj.on_event(make_event(type="x"))
        state1 = proj.get_state()
        state2 = proj.get_state()
        assert state1.count == state2.count
        # 修改返回值不影响内部状态
        assert state1.model_config.get("frozen", False) is True


class TestReset:
    def test_clears_state(self):
        proj = ConcreteProjection()
        proj.on_event(make_event(type="x"))
        proj.on_event(make_event(type="y"))
        assert proj.count == 2
        proj.reset()
        assert proj.count == 0
        assert proj.types_seen == []
        state = proj.get_state()
        assert state.count == 0


class TestSnapshot:
    def test_save_snapshot(self):
        proj = ConcreteProjection()
        proj.on_event(make_event(type="x"))
        snap = proj.save_snapshot()
        assert snap["count"] == 1
        assert "x" in snap["types_seen"]

    def test_load_snapshot(self):
        proj = SnapshotProjection()
        proj.load_snapshot({"data": {"k": "v"}})
        assert proj.data == {"k": "v"}

    def test_load_snapshot_not_implemented(self):
        proj = ConcreteProjection()
        with pytest.raises(NotImplementedError):
            proj.load_snapshot({"count": 10})

    def test_snapshot_roundtrip(self):
        proj = SnapshotProjection()
        proj._process_event(make_event(type="set", payload={"a": 1}))
        snap = proj.save_snapshot()

        proj2 = SnapshotProjection()
        proj2.load_snapshot(snap)
        assert proj2.data == {"a": 1}
