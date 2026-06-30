"""MemoryProjection — 记忆投影。

从事件流中提取消息，维护滑动窗口和摘要。
使用轻量级内部实现，不依赖外部 config。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edas.projections.base import Projection
from edas.types import Event, ModeState

_project_root = str(Path(__file__).parent.parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)


# ── 轻量级内部消息结构 ─────────────────────────

@dataclass
class SimpleMessage:
    agent_id: str
    content: str
    round: int
    speech_type: str = ""
    mentions: list[str] = field(default_factory=list)


@dataclass
class SimpleSummary:
    text: str
    round_range: tuple[int, int] = (0, 0)


class SimpleConversationStream:
    """轻量级对话流，不依赖外部 config。"""
    def __init__(self, max_messages: int = 100):
        self.messages: list[SimpleMessage] = []
        self.summaries: list[SimpleSummary] = []
        self.max_messages = max_messages

    def add_message(self, msg: SimpleMessage):
        self.messages.append(msg)
        # 滑动窗口：超过 max_messages 时压缩旧消息
        if len(self.messages) > self.max_messages:
            batch = self.messages[:5]
            summary_text = " ".join(m.content[:50] for m in batch)
            self.summaries.append(SimpleSummary(
                text=summary_text,
                round_range=(batch[0].round, batch[-1].round),
            ))
            self.messages = self.messages[5:]

    def get_recent(self, n: int = 12) -> list[SimpleMessage]:
        return self.messages[-n:]

    def get_summaries(self) -> list[SimpleSummary]:
        return self.summaries


# ── 状态模型 ───────────────────────────────────

class MemoryState(ModeState):
    """记忆的类型化状态快照。"""
    recent_messages: list[dict] = []
    summaries: list[dict] = []
    whiteboard_brief: str = ""


# ── Projection ─────────────────────────────────

class MemoryProjection(Projection):
    """从 speech 事件中提取消息，维护滑动窗口。"""

    projection_id = "memory"

    def __init__(self) -> None:
        super().__init__()
        self._stream = SimpleConversationStream()

    def _process_event(self, event: Event) -> None:
        if event.type == "speech":
            payload = event.payload
            msg = SimpleMessage(
                agent_id=event.agent_id,
                content=payload.get("content", payload.get("speech", "")),
                round=event.round,
                speech_type=payload.get("speech_type", ""),
                mentions=payload.get("mentions", []),
            )
            self._stream.add_message(msg)

    def get_state(self) -> MemoryState:
        recent = self._stream.get_recent(12)
        summaries = self._stream.get_summaries()

        recent_dicts = [
            {
                "agent_id": m.agent_id,
                "content": m.content,
                "round": m.round,
                "speech_type": m.speech_type,
                "mentions": m.mentions,
            }
            for m in recent
        ]

        summary_dicts = [
            {"text": s.text, "round_range": s.round_range}
            for s in summaries
        ]

        return MemoryState(
            recent_messages=recent_dicts,
            summaries=summary_dicts,
        )

    def reset(self) -> None:
        self._stream = SimpleConversationStream()

    @property
    def stream(self) -> SimpleConversationStream:
        return self._stream
