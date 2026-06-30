"""Tests for edas.projections.memory — MemoryProjection。"""
import sys
from pathlib import Path

import pytest

_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from edas.projections.memory import MemoryProjection, MemoryState
from edas.types import Event


def make_speech(agent_id: str, content: str, round_num: int = 1) -> Event:
    return Event(
        type="speech",
        agent_id=agent_id,
        round=round_num,
        payload={"content": content},
        visible_to=["*"],
    )


class TestMemoryProjectionBasic:
    def test_empty_state(self):
        proj = MemoryProjection()
        state = proj.get_state()
        assert isinstance(state, MemoryState)
        assert state.recent_messages == []
        assert state.summaries == []

    def test_reset(self):
        proj = MemoryProjection()
        proj.on_event(make_speech("A", "hello"))
        assert len(proj.get_state().recent_messages) > 0
        proj.reset()
        assert len(proj.get_state().recent_messages) == 0


class TestMemoryProjectionEvents:
    def test_speech_adds_message(self):
        proj = MemoryProjection()
        proj.on_event(make_speech("A", "你好世界"))
        state = proj.get_state()
        assert len(state.recent_messages) == 1
        assert state.recent_messages[0]["agent_id"] == "A"
        assert state.recent_messages[0]["content"] == "你好世界"

    def test_multiple_speeches(self):
        proj = MemoryProjection()
        proj.on_event(make_speech("A", "hello", 1))
        proj.on_event(make_speech("B", "world", 2))
        proj.on_event(make_speech("A", "again", 3))
        state = proj.get_state()
        assert len(state.recent_messages) == 3

    def test_non_speech_event_ignored(self):
        proj = MemoryProjection()
        proj.on_event(Event(type="round_end", round=1))
        proj.on_event(Event(type="system", payload={"info": "test"}))
        state = proj.get_state()
        assert len(state.recent_messages) == 0

    def test_speech_type_preserved(self):
        proj = MemoryProjection()
        proj.on_event(Event(
            type="speech",
            agent_id="A",
            round=1,
            payload={"content": "thesis", "speech_type": "thesis"},
            visible_to=["*"],
        ))
        state = proj.get_state()
        assert state.recent_messages[0]["speech_type"] == "thesis"

    def test_mentions_preserved(self):
        proj = MemoryProjection()
        proj.on_event(Event(
            type="speech",
            agent_id="A",
            round=1,
            payload={"content": "ask B", "mentions": ["B"]},
            visible_to=["*"],
        ))
        state = proj.get_state()
        assert state.recent_messages[0]["mentions"] == ["B"]


class TestMemoryProjectionReplayGuard:
    def test_during_replay_still_processes(self):
        """回放时 _process_event 仍然执行。"""
        proj = MemoryProjection()
        with proj.replay_guard():
            proj.on_event(make_speech("A", "hello"))
        state = proj.get_state()
        assert len(state.recent_messages) == 1


class TestMemoryProjectionProperties:
    def test_stream_property(self):
        proj = MemoryProjection()
        assert proj.stream is not None
        assert hasattr(proj.stream, 'add_message')
