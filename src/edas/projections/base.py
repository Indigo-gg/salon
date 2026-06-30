"""Projection 基类 — 从 EventStream 物化出的只读状态视图。

每个 Projection 负责一种状态：ClaimGraph、积分板、物品栏……
类比：EventStream 是银行流水，Projection 是你的账户余额。
流水不可改，余额从流水算出来。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any

from edas.types import Event, ModeState


class Projection(ABC):
    """投影基类。每个模式注册自己需要的 Projection。

    设计约束：
    - _process_event(): 核心状态更新，始终执行
    - _on_event_side_effect(): 可选钩子，仅允许 Snapshot 触发和内部统计
      不允许外部 I/O（网络、磁盘、消息队列）
    - replay_guard(): 回放期间自动跳过 _on_event_side_effect
    - get_state(): 返回类型化 BaseModel 副本（只读）
    """

    projection_id: str = ""

    def __init__(self) -> None:
        self._replay_mode: bool = False

    # ── 事件处理 ───────────────────────────────

    def on_event(self, event: Event) -> None:
        """收到一条新事件时调用。内部串联核心逻辑和副作用。"""
        self._process_event(event)
        if not self._replay_mode:
            self._on_event_side_effect(event)

    @abstractmethod
    def _process_event(self, event: Event) -> None:
        """核心状态更新逻辑。子类必须实现。

        在这里根据事件类型更新内部数据结构。
        这个方法在正常运行和回放时都会执行。
        """

    def _on_event_side_effect(self, event: Event) -> None:
        """可选副作用钩子。回放时自动跳过。

        仅允许：
        1. Snapshot 触发（save_snapshot）
        2. 内部统计更新（计数器等）

        不允许：
        1. 外部 I/O（网络、磁盘、消息队列）
        2. 修改其他 Projection 的状态
        3. 向 EventStream 追加事件（会形成循环）
        """
        pass

    # ── 状态查询 ───────────────────────────────

    @abstractmethod
    def get_state(self) -> ModeState:
        """返回当前状态的类型化快照。

        返回值必须是 ModeState（Pydantic BaseModel）子类。
        Provider/Rule 通过这个接口读取状态，保证类型安全。
        返回的是数据副本，不是内部引用。
        """

    @abstractmethod
    def reset(self) -> None:
        """清空状态（用于测试或会话重启）。"""

    # ── Snapshot ───────────────────────────────

    def save_snapshot(self) -> dict[str, Any]:
        """序列化当前状态。默认调用 get_state().model_dump()。"""
        return self.get_state().model_dump()

    def load_snapshot(self, data: dict[str, Any]) -> None:
        """从快照恢复状态。子类可覆盖以优化反序列化。"""
        raise NotImplementedError(
            f"{self.__class__.__name__} 未实现 load_snapshot。"
            "如果需要 Snapshot 支持，请覆盖此方法。"
        )

    # ── 回放保护 ───────────────────────────────

    @contextmanager
    def replay_guard(self):
        """回放期间禁用副作用。

        用法：
            with projection.replay_guard():
                for event in events:
                    projection.on_event(event)
        """
        old = self._replay_mode
        self._replay_mode = True
        try:
            yield
        finally:
            self._replay_mode = old
