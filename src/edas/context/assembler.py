"""ContextAssembler — 上下文组装器。

为每个 Agent 组装个性化的 prompt 上下文。
使用瀑布流（贪婪）分配算法：高优先级先"吃饱"，剩下的给低优先级。
"""
from __future__ import annotations

from edas.context.provider import ContextProvider
from edas.types import ModeState, estimate_tokens


class ContextAssembler:
    """上下文组装器。

    算法（瀑布流/贪婪分配）：
    1. 按 priority 升序排序所有 Provider
    2. 依次调用每个 Provider，传入剩余 token 预算
    3. Provider 自行决定输出多少（优雅降级）
    4. 扣除已用 token，继续下一个 Provider
    5. 拼接所有 Provider 的输出
    """

    def __init__(self) -> None:
        self.providers: list[ContextProvider] = []

    def register(self, provider: ContextProvider) -> None:
        """注册一个 Provider。自动按 priority 排序。"""
        self.providers.append(provider)
        self.providers.sort(key=lambda p: p.priority)

    def assemble(self, agent_id: str, state: ModeState, token_budget: int) -> str:
        """组装上下文。

        瀑布流分配：高优先级先拿，剩余给低优先级。
        这保证了系统规则和人格永远优先，不会因为 token 紧张被截断。
        """
        sections: list[str] = []
        remaining_budget = token_budget

        for provider in self.providers:
            if remaining_budget <= 0:
                break

            text = provider.inject(agent_id, state, max_tokens=remaining_budget)
            if text:
                sections.append(text)
                used = estimate_tokens(text)
                remaining_budget -= used

        return "\n\n".join(sections)
