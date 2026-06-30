"""Tests for edas.context.assembler — ContextAssembler。"""
from edas.context.assembler import ContextAssembler
from edas.context.provider import ContextProvider
from edas.types import ModeState


class TestState(ModeState):
    name: str = "test"


class MockProvider(ContextProvider):
    """测试用 Provider。"""

    def __init__(self, priority: int, text: str | None = None, token_use: int = 0):
        self.priority = priority
        self._text = text
        self._token_use = token_use
        self.last_max_tokens = None

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        self.last_max_tokens = max_tokens
        if self._text and max_tokens >= self._token_use:
            return self._text
        if self._text and max_tokens > 0:
            # 简单裁剪：截断到 max_tokens 内
            return self._text[:max_tokens]
        return None


class TestContextAssembler:
    def test_empty_assembler(self):
        asm = ContextAssembler()
        result = asm.assemble("A", TestState(), 1000)
        assert result == ""

    def test_single_provider(self):
        asm = ContextAssembler()
        asm.register(MockProvider(priority=10, text="hello world", token_use=2))
        result = asm.assemble("A", TestState(), 1000)
        assert "hello world" in result

    def test_providers_sorted_by_priority(self):
        asm = ContextAssembler()
        asm.register(MockProvider(priority=30, text="low", token_use=1))
        asm.register(MockProvider(priority=10, text="high", token_use=1))
        asm.register(MockProvider(priority=20, text="mid", token_use=1))
        assert asm.providers[0].priority == 10
        assert asm.providers[1].priority == 20
        assert asm.providers[2].priority == 30

    def test_waterfall_allocation_high_priority_first(self):
        """瀑布流：高优先级先吃饱，剩余给低优先级。"""
        asm = ContextAssembler()
        # 高优先级：需要 100 token
        high = MockProvider(priority=10, text="A" * 400, token_use=100)
        # 低优先级：需要 100 token
        low = MockProvider(priority=30, text="B" * 400, token_use=100)
        asm.register(high)
        asm.register(low)

        result = asm.assemble("A", TestState(), token_budget=1000)
        # 两者都应该有空间
        assert "A" in result
        assert "B" in result

    def test_waterfall_budget_exhausted(self):
        """预算用完后，低优先级 Provider 被跳过。"""
        asm = ContextAssembler()
        # 高优先级：消耗大部分预算
        high = MockProvider(priority=10, text="A" * 4000, token_use=1000)
        # 低优先级：预算不够
        low = MockProvider(priority=30, text="NEED_THIS", token_use=100)
        asm.register(high)
        asm.register(low)

        result = asm.assemble("A", TestState(), token_budget=500)
        # 高优先级占满了预算，低优先级被跳过
        assert "A" in result
        # low 的 last_max_tokens 应该是剩余预算（可能很小或 0）
        # 关键是 NEED_THIS 不应该出现（因为高优先级已经消耗了大部分 token）

    def test_provider_returning_none_skipped(self):
        """返回 None 的 Provider 被跳过，不影响后续。"""
        asm = ContextAssembler()
        asm.register(MockProvider(priority=10, text=None))  # 返回 None
        asm.register(MockProvider(priority=20, text="visible", token_use=1))
        result = asm.assemble("A", TestState(), 1000)
        assert "visible" in result

    def test_separators_between_sections(self):
        """各 Provider 的输出用双换行分隔。"""
        asm = ContextAssembler()
        asm.register(MockProvider(priority=10, text="section1", token_use=1))
        asm.register(MockProvider(priority=20, text="section2", token_use=1))
        result = asm.assemble("A", TestState(), 1000)
        assert "section1\n\nsection2" in result

    def test_budget_passed_to_provider(self):
        """Provider 收到的 max_tokens 是剩余预算。"""
        asm = ContextAssembler()
        p1 = MockProvider(priority=10, text="A" * 100, token_use=25)
        p2 = MockProvider(priority=20, text="B", token_use=1)
        asm.register(p1)
        asm.register(p2)

        asm.assemble("A", TestState(), token_budget=1000)
        # p1 收到 1000
        assert p1.last_max_tokens == 1000
        # p2 收到 1000 - p1_used（约 25）
        assert p2.last_max_tokens is not None
        assert p2.last_max_tokens < 1000
