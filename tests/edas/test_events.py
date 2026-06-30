"""Tests for edas.events — EventStream。"""
import pytest

from edas.events import EventStream
from edas.types import Event, EventFilter


def make_event(**kwargs) -> Event:
    """测试辅助：创建事件。"""
    defaults = dict(type="speech", agent_id="A", payload={}, visible_to=["*"])
    defaults.update(kwargs)
    return Event(**defaults)


class TestEventStreamAppend:
    def test_append_and_query_all(self):
        stream = EventStream()
        e1 = make_event(type="speech")
        e2 = make_event(type="action")
        stream.append(e1)
        stream.append(e2)
        assert len(stream.query()) == 2

    def test_append_notifies_subscriber(self):
        stream = EventStream()
        received = []
        stream.on_event = lambda e: received.append(e)
        # 使用 Protocol 兼容的对象
        class Collector:
            def on_event(self, event):
                received.append(event)
        collector = Collector()
        stream.subscribe(collector)

        e = make_event(type="speech")
        stream.append(e)
        assert len(received) == 1
        assert received[0] is e

    def test_append_notifies_multiple_subscribers(self):
        stream = EventStream()
        received_a, received_b = [], []
        class CollectorA:
            def on_event(self, event): received_a.append(event)
        class CollectorB:
            def on_event(self, event): received_b.append(event)
        stream.subscribe(CollectorA())
        stream.subscribe(CollectorB())

        stream.append(make_event())
        assert len(received_a) == 1
        assert len(received_b) == 1

    def test_unsubscribe(self):
        stream = EventStream()
        received = []
        class Collector:
            def on_event(self, event): received.append(event)
        sub = Collector()
        stream.subscribe(sub)
        stream.append(make_event())
        stream.unsubscribe(sub)
        stream.append(make_event())
        assert len(received) == 1


class TestEventStreamQuery:
    def test_query_by_type(self):
        stream = EventStream()
        stream.append(make_event(type="speech"))
        stream.append(make_event(type="action"))
        stream.append(make_event(type="speech"))

        result = stream.query(EventFilter(types=["speech"]))
        assert len(result) == 2

    def test_query_by_agent_id(self):
        stream = EventStream()
        stream.append(make_event(agent_id="A"))
        stream.append(make_event(agent_id="B"))

        result = stream.query(EventFilter(agent_id="A"))
        assert len(result) == 1

    def test_query_by_after_round(self):
        stream = EventStream()
        stream.append(make_event(round=1))
        stream.append(make_event(round=3))
        stream.append(make_event(round=5))

        result = stream.query(EventFilter(after_round=2))
        assert len(result) == 2
        assert all(e.round > 2 for e in result)

    def test_query_by_after_event_id(self):
        stream = EventStream()
        e1 = make_event(round=1)
        e2 = make_event(round=2)
        e3 = make_event(round=3)
        stream.append(e1)
        stream.append(e2)
        stream.append(e3)

        result = stream.query(EventFilter(after_event_id=e1.id))
        assert len(result) == 2
        assert result[0].id == e2.id

    def test_query_returns_copy(self):
        stream = EventStream()
        stream.append(make_event())
        result = stream.query()
        result.clear()
        assert len(stream.query()) == 1  # 原始数据不受影响

    def test_query_no_filter_returns_all(self):
        stream = EventStream()
        stream.append(make_event())
        stream.append(make_event())
        assert len(stream.query()) == 2


class TestEventStreamSnapshot:
    def test_save_and_load_snapshot(self):
        stream = EventStream()
        stream.save_snapshot("proj_a", {"data": 1}, round=5, event_id="e5")
        snap = stream.load_snapshot("proj_a")
        assert snap is not None
        assert snap.state == {"data": 1}
        assert snap.round == 5
        assert snap.event_id == "e5"

    def test_load_nonexistent_returns_none(self):
        stream = EventStream()
        assert stream.load_snapshot("nonexistent") is None

    def test_save_overwrites_previous(self):
        stream = EventStream()
        stream.save_snapshot("proj_a", {"v": 1}, round=1, event_id="e1")
        stream.save_snapshot("proj_a", {"v": 2}, round=2, event_id="e2")
        snap = stream.load_snapshot("proj_a")
        assert snap.state == {"v": 2}
        assert snap.round == 2


class TestEventStreamProperties:
    def test_length(self):
        stream = EventStream()
        assert stream.length == 0
        stream.append(make_event())
        assert stream.length == 1

    def test_last_event(self):
        stream = EventStream()
        assert stream.last_event is None
        e = make_event(type="test")
        stream.append(e)
        assert stream.last_event is e

    def test_get_last_event_id(self):
        stream = EventStream()
        assert stream.get_last_event_id() is None
        e = make_event()
        stream.append(e)
        assert stream.get_last_event_id() == e.id
