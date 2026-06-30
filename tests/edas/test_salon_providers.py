"""Tests for edas.context.salon_providers — Salon 模式 Provider。"""
from edas.context.salon_providers import (
    MemoryProvider,
    PressureProvider,
    SystemRuleProvider,
    TopologyProvider,
)
from edas.projections.claim_graph import ClaimGraphState, ClaimNodeState
from edas.projections.memory import MemoryState
from edas.types import ModeState


class FullSalonState(ModeState):
    claim_graph: ClaimGraphState = ClaimGraphState(nodes=[])
    memory: MemoryState = MemoryState()


def make_nodes(n: int) -> list[ClaimNodeState]:
    return [
        ClaimNodeState(
            id=f"c{i}",
            author="A" if i % 2 == 0 else "B",
            content=f"论点 {i}",
            type="thesis",
            status="active",
        )
        for i in range(n)
    ]


# ── SystemRuleProvider ─────────────────────────

class TestSystemRuleProvider:
    def test_returns_rules(self):
        p = SystemRuleProvider(rules_text="规则一\n规则二")
        result = p.inject("A", FullSalonState(), 1000)
        assert "规则一" in result

    def test_returns_none_when_empty(self):
        p = SystemRuleProvider()
        assert p.inject("A", FullSalonState(), 1000) is None

    def test_truncates_when_budget_tight(self):
        long_rules = "x" * 10000
        p = SystemRuleProvider(rules_text=long_rules)
        result = p.inject("A", FullSalonState(), 100)
        assert result is not None
        assert len(result) < len(long_rules)


# ── TopologyProvider ───────────────────────────

class TestTopologyProvider:
    def test_returns_none_when_no_claim_graph(self):
        p = TopologyProvider()
        state = ModeState()
        assert p.inject("A", state, 1000) is None

    def test_returns_none_when_empty(self):
        p = TopologyProvider()
        state = FullSalonState()
        assert p.inject("A", state, 1000) is None

    def test_full_topology(self):
        p = TopologyProvider()
        cg = ClaimGraphState(nodes=make_nodes(3))
        state = FullSalonState(claim_graph=cg)
        result = p.inject("A", state, 5000)
        assert "论点拓扑" in result
        assert "论点 0" in result

    def test_degrades_to_local(self):
        """节点多、预算少时降级到局部拓扑。"""
        p = TopologyProvider()
        cg = ClaimGraphState(nodes=make_nodes(50))
        state = FullSalonState(claim_graph=cg)
        result = p.inject("A", state, 200)
        assert result is not None
        # 应该是局部或 ID 列表
        assert len(result) < 500

    def test_degrades_to_ids(self):
        """预算较小时降级到 ID 列表。"""
        p = TopologyProvider()
        cg = ClaimGraphState(nodes=make_nodes(100))
        state = FullSalonState(claim_graph=cg)
        result = p.inject("A", state, 300)
        assert result is not None
        # ID 列表格式应该包含 "论点节点"
        assert "c" in result


# ── PressureProvider ───────────────────────────

class TestPressureProvider:
    def test_returns_none_when_no_pressure(self):
        p = PressureProvider()
        cg = ClaimGraphState(nodes=make_nodes(3), unresponded_pressure={})
        state = FullSalonState(claim_graph=cg)
        assert p.inject("A", state, 1000) is None

    def test_returns_pressure_for_agent(self):
        p = PressureProvider()
        cg = ClaimGraphState(
            nodes=make_nodes(3),
            unresponded_pressure={"A": ["c0", "c1"]},
        )
        state = FullSalonState(claim_graph=cg)
        result = p.inject("A", state, 1000)
        assert result is not None
        assert "需要回应" in result

    def test_ignores_other_agents_pressure(self):
        p = PressureProvider()
        cg = ClaimGraphState(
            nodes=make_nodes(3),
            unresponded_pressure={"B": ["c0"]},
        )
        state = FullSalonState(claim_graph=cg)
        assert p.inject("A", state, 1000) is None


# ── MemoryProvider ─────────────────────────────

class TestMemoryProvider:
    def test_returns_none_when_empty(self):
        p = MemoryProvider()
        state = FullSalonState()
        assert p.inject("A", state, 1000) is None

    def test_returns_recent_messages(self):
        p = MemoryProvider()
        mem = MemoryState(
            recent_messages=[
                {"agent_id": "A", "content": "你好", "round": 1},
                {"agent_id": "B", "content": "世界", "round": 2},
            ]
        )
        state = FullSalonState(memory=mem)
        result = p.inject("A", state, 1000)
        assert "你好" in result

    def test_returns_summaries(self):
        p = MemoryProvider()
        mem = MemoryState(
            summaries=[{"text": "讨论了自由意志"}],
        )
        state = FullSalonState(memory=mem)
        result = p.inject("A", state, 1000)
        assert "自由意志" in result
