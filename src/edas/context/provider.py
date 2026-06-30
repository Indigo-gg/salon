"""ContextProvider — 上下文提供器基类。

每个 Provider 负责一块信息（灵魂、拓扑、记忆……）。
ContextAssembler 按 priority 排序调用各 Provider。
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from edas.types import ModeState


class ContextProvider(ABC):
    """上下文提供器基类。

    priority: 数字越小越优先注入（系统规则 > 人格 > 拓扑 > 记忆）。
    inject(): 在给定的 token 预算内生成上下文文本。
    """

    priority: int = 0

    @abstractmethod
    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        """为指定 Agent 生成上下文文本。

        优雅降级：Provider 自行决定如何在 token 限制内输出最有价值的信息。
        - 预算充足 → 完整输出
        - 预算紧张 → 裁剪到核心信息
        - 实在放不下 → 返回 None

        Args:
            agent_id: 目标 Agent
            state: 当前状态（ModeState 聚合）
            max_tokens: 本 Provider 可用的最大 token 数

        Returns:
            上下文文本，或 None 表示不注入。
        """
        ...
