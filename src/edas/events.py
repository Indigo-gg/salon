"""EventStream — append-only 事件日志。

系统的"黑匣子"。所有发生过的事情都以不可变事件的形式追加到这里。
Projection（状态视图）从这里读取事件、构建当前状态。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from edas.types import Event, EventFilter, Snapshot

if TYPE_CHECKING:
    from edas.projections.base import Projection


class EventSubscriber(Protocol):
    """事件订阅者协议。Projection 通过实现此接口接收事件通知。"""
    def on_event(self, event: Event) -> None: ...


class EventStream:
    """append-only 事件日志。

    - 事件只能追加，不能修改、不能删除
    - 新事件 append 后自动推送给所有已注册的 Projection
    - 支持按条件查询历史事件
    - 支持 Projection 状态快照的保存/加载
    """

    def __init__(self) -> None:
        self._events: list[Event] = []
        self._subscribers: list[EventSubscriber] = []
        self._snapshots: dict[str, Snapshot] = {}

    # ── 核心操作 ───────────────────────────────

    def append(self, event: Event) -> None:
        """追加一条事件。所有已注册的 subscriber 会被通知。"""
        self._events.append(event)
        for sub in self._subscribers:
            sub.on_event(event)

    def query(self, filter: EventFilter | None = None) -> list[Event]:
        """按条件查询历史事件。返回副本列表。"""
        if filter is None:
            return list(self._events)

        result = self._events
        if filter.types is not None:
            result = [e for e in result if e.type in filter.types]
        if filter.agent_id is not None:
            result = [e for e in result if e.agent_id == filter.agent_id]
        if filter.after_round is not None:
            result = [e for e in result if e.round > filter.after_round]
        if filter.after_event_id is not None:
            idx = self._find_event_index(filter.after_event_id)
            if idx >= 0:
                result = [e for e in result if self._events.index(e) > idx]
        return result

    def subscribe(self, subscriber: EventSubscriber) -> None:
        """注册一个事件订阅者，新事件到来时自动通知。"""
        if subscriber not in self._subscribers:
            self._subscribers.append(subscriber)

    def unsubscribe(self, subscriber: EventSubscriber) -> None:
        """取消注册。"""
        self._subscribers.remove(subscriber)

    # ── Snapshot ───────────────────────────────

    def save_snapshot(
        self, projection_id: str, state: dict, round: int, event_id: str
    ) -> None:
        """保存某个 Projection 的状态快照。"""
        self._snapshots[projection_id] = Snapshot(
            projection_id=projection_id,
            state=state,
            round=round,
            event_id=event_id,
        )

    def load_snapshot(self, projection_id: str) -> Snapshot | None:
        """加载最近一次快照。"""
        return self._snapshots.get(projection_id)

    # ── 查询辅助 ───────────────────────────────

    @property
    def length(self) -> int:
        """当前事件总数。"""
        return len(self._events)

    @property
    def last_event(self) -> Event | None:
        """最后一条事件。"""
        return self._events[-1] if self._events else None

    def get_last_event_id(self) -> str | None:
        """最后一条事件的 ID。"""
        e = self.last_event
        return e.id if e else None

    # ── 内部方法 ───────────────────────────────

    def _find_event_index(self, event_id: str) -> int:
        """查找事件在列表中的索引，找不到返回 -1。"""
        for i, e in enumerate(self._events):
            if e.id == event_id:
                return i
        return -1
