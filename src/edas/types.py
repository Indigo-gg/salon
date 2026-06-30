"""EDAS 核心类型定义。

零外部依赖（仅 pydantic）。所有模块共享的基础类型。
"""
from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict


# ──────────────────────────────────────────────
# Event
# ──────────────────────────────────────────────

class Event(BaseModel):
    """不可变事件。EventStream 的原子单位。"""
    model_config = ConfigDict(frozen=True)

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    round: int = 0
    agent_id: str = "__system__"
    type: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    visible_to: list[str] = field(default_factory=lambda: ["*"])
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    schema_version: int = 1


class EventFilter(BaseModel):
    """事件查询过滤器。"""
    types: list[str] | None = None
    agent_id: str | None = None
    after_round: int | None = None
    after_event_id: str | None = None


@dataclass
class Snapshot:
    """Projection 状态快照。"""
    projection_id: str
    state: dict[str, Any]
    round: int
    event_id: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# ──────────────────────────────────────────────
# ModeState
# ──────────────────────────────────────────────

class ModeState(BaseModel):
    """所有模式状态聚合的基类。

    frozen=True 提供浅层不可变性（防止整体替换字段）。
    深层不可变性（如 list 内容不可修改）靠约定，不靠类型系统。
    这是 Python 生态中的务实做法。
    """
    model_config = ConfigDict(frozen=True)


# ──────────────────────────────────────────────
# Action 定义
# ──────────────────────────────────────────────

@dataclass
class Precondition:
    """动作前置条件。check_name 引用 PreconditionRegistry 中的注册函数。"""
    check_name: str
    reason: str


@dataclass
class ActionDef:
    """一个动作的定义。

    params_schema 支持两种形式：
    - 静态 dict：固定的 JSON Schema
    - Callable[[ModeState], dict]：动态生成（如剧本杀中 search_room 的 target 需要当前房间的真实物品）
    """
    type: str
    description: str
    params_schema: dict[str, Any] | Callable[[ModeState], dict[str, Any]]
    preconditions: list[Precondition] = field(default_factory=list)

    def check_preconditions(
        self, agent_id: str, state: ModeState, registry: 'PreconditionRegistry'
    ) -> tuple[bool, str | None]:
        """检查所有前置条件。返回 (通过, 不通过原因)。"""
        for pre in self.preconditions:
            fn = registry.get(pre.check_name)
            if not fn(agent_id, state):
                return False, pre.reason
        return True, None


# ──────────────────────────────────────────────
# ActionConstraint（统一 Precondition + Rule）
# ──────────────────────────────────────────────

class ConstraintKind(str, Enum):
    PRECONDITION = "precondition"  # 能力检查："你能不能做"（很少变，跨模式复用高）
    RULE = "rule"                  # 合规检查："当前场景允不允许做"（可能每轮变，模式专属）


class ActionConstraint(ABC):
    """统一的动作约束。

    合并了 Precondition（能力检查）和 Rule（合规检查）为单一接口。
    通过 kind 属性保留语义区分，用于调试日志。
    """

    @abstractmethod
    def check(self, action: ActionDef, agent_id: str, state: ModeState) -> tuple[bool, str]:
        """检查动作是否被允许。返回 (通过, 不通过原因)。"""

    @property
    def kind(self) -> ConstraintKind:
        """语义标签。"""
        return ConstraintKind.PRECONDITION

    @property
    def name(self) -> str:
        """约束名称，用于调试。"""
        return self.__class__.__name__


# ──────────────────────────────────────────────
# PreconditionRegistry（注册表模式，支持 YAML 序列化）
# ──────────────────────────────────────────────

class PreconditionRegistry:
    """前置条件注册表。check 函数通过字符串名引用，可序列化到 YAML。"""
    _checks: dict[str, Callable[[str, ModeState], bool]] = {}

    @classmethod
    def register(cls, name: str):
        """装饰器：注册一个前置条件检查函数。"""
        def decorator(fn: Callable[[str, ModeState], bool]):
            cls._checks[name] = fn
            return fn
        return decorator

    @classmethod
    def get(cls, name: str) -> Callable[[str, ModeState], bool]:
        if name not in cls._checks:
            raise KeyError(f"Precondition '{name}' not registered. "
                           f"Available: {list(cls._checks.keys())}")
        return cls._checks[name]

    @classmethod
    def clear(cls):
        """清空注册表（用于测试）。"""
        cls._checks.clear()


# ──────────────────────────────────────────────
# Scheduler 相关
# ──────────────────────────────────────────────

@dataclass
class PriorityResult:
    """调度结果。"""
    ranked_ids: list[str]
    scores: dict[str, float] = field(default_factory=dict)
    skip_ids: list[str] = field(default_factory=list)


# ──────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────

def generate_event_id() -> str:
    """生成全局唯一事件 ID。"""
    return uuid.uuid4().hex[:12]


def now_iso() -> str:
    """返回当前 UTC 时间的 ISO 8601 字符串。"""
    return datetime.now(timezone.utc).isoformat()


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数。中文约 1.5 字/token，英文约 4 字符/token。"""
    if not text:
        return 0
    chinese_chars = sum(1 for c in text if '一' <= c <= '鿿')
    other_chars = len(text) - chinese_chars
    return int(chinese_chars / 1.5 + other_chars / 4)
