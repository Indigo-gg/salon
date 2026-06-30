"""Tests for edas.scheduler — Scheduler + TerminationPolicy。"""
import pytest

from edas.projections.base import Projection
from edas.scheduler import PressureScheduler, RoundRobinScheduler, TerminationPolicy
from edas.types import ModeState


# ── 测试辅助 ───────────────────────────────────

class SimpleState(ModeState):
    claim_graph: dict = {}
    novelty_score: float = 0.5
    recent_messages: list[dict] = []


class FakeProjection(Projection):
    """测试用 Projection。"""
    projection_id = "fake"

    def __init__(self, state_data: dict | None = None):
        super().__init__()
        self._state_data = state_data or {}

    def _process_event(self, event):
        pass

    def get_state(self):
        return SimpleState(**self._state_data)

    def reset(self):
        pass


# ── TerminationPolicy ──────────────────────────

class TestTerminationPolicy:
    def test_default_never_terminates(self):
        policy = TerminationPolicy()
        cont, reason = policy.should_continue(1, {})
        assert cont is True

    def test_max_rounds(self):
        policy = TerminationPolicy({"max_rounds": 10})
        assert policy.should_continue(9, {})[0] is True
        assert policy.should_continue(10, {})[0] is False
        assert policy.should_continue(11, {})[0] is False

    def test_min_rounds(self):
        policy = TerminationPolicy({"min_rounds": 3})
        assert policy.should_continue(1, {})[0] is True
        assert policy.should_continue(2, {})[0] is True
        assert policy.should_continue(5, {})[0] is True  # 超过 min 后由其他条件决定

    def test_min_and_max_combined(self):
        policy = TerminationPolicy({"min_rounds": 3, "max_rounds": 10})
        assert policy.should_continue(1, {})[0] is True   # < min
        assert policy.should_continue(5, {})[0] is True    # between
        assert policy.should_continue(10, {})[0] is False  # >= max

    def test_novelty_threshold(self):
        policy = TerminationPolicy({"novelty_threshold": 0.3})

        # novelty 高于阈值 → 继续
        proj = FakeProjection({"novelty_score": 0.5})
        cont, _ = policy.should_continue(5, {"claim_graph": proj})
        assert cont is True

        # novelty 低于阈值 → 终止
        proj = FakeProjection({"novelty_score": 0.1})
        cont, reason = policy.should_continue(5, {"claim_graph": proj})
        assert cont is False
        assert "新论点" in reason

    def test_novelty_no_projection(self):
        """没有 claim_graph projection 时不检查 novelty。"""
        policy = TerminationPolicy({"novelty_threshold": 0.3})
        cont, _ = policy.should_continue(5, {})
        assert cont is True


# ── PressureScheduler ──────────────────────────

class TestPressureScheduler:
    def test_basic_priority(self):
        scheduler = PressureScheduler()
        state = SimpleState()
        result = scheduler.compute_priority(["A", "B", "C"], state, {})
        assert len(result.ranked_ids) == 3
        assert set(result.ranked_ids) == {"A", "B", "C"}

    def test_silence_gives_higher_priority(self):
        """沉默更久的 Agent 优先级更高。"""
        scheduler = PressureScheduler()
        state = SimpleState()

        # 模拟 memory projection：B 沉默更久
        class MemoryProj(FakeProjection):
            projection_id = "memory"
            def get_state(self):
                return SimpleState(
                    recent_messages=[
                        {"agent_id": "A", "round": 3, "content": "hello", "speech_type": "thesis", "mentions": []},
                        {"agent_id": "A", "round": 2, "content": "hi", "speech_type": "thesis", "mentions": []},
                        {"agent_id": "A", "round": 1, "content": "hey", "speech_type": "thesis", "mentions": []},
                    ]
                )

        projections = {"memory": MemoryProj()}
        result = scheduler.compute_priority(["A", "B"], state, projections)
        # B 从未发言，沉默轮次最高，应该排第一
        assert result.ranked_ids[0] == "B"

    def test_red_line_for_extreme_silence(self):
        """沉默 ≥3 轮触发红线，分数直接 999。"""
        scheduler = PressureScheduler()
        state = SimpleState()

        # A 最近一轮发言了，B 从未发言
        class MemoryProj(FakeProjection):
            projection_id = "memory"
            def get_state(self):
                return SimpleState(
                    recent_messages=[
                        {"agent_id": "A", "round": 3, "content": "x", "speech_type": "thesis", "mentions": []},
                    ]
                )

        projections = {"memory": MemoryProj()}
        result = scheduler.compute_priority(["A", "B"], state, projections)
        # B 沉默了 3 轮（round 3 - 0 = 3），触发红线
        assert result.scores["B"] == 999.0

    def test_scores_are_numeric(self):
        scheduler = PressureScheduler()
        state = SimpleState()
        result = scheduler.compute_priority(["A", "B"], state, {})
        for score in result.scores.values():
            assert isinstance(score, (int, float))


# ── RoundRobinScheduler ────────────────────────

class TestRoundRobinScheduler:
    def test_preserves_order(self):
        scheduler = RoundRobinScheduler()
        state = SimpleState()
        result = scheduler.compute_priority(["A", "B", "C"], state, {})
        assert result.ranked_ids == ["A", "B", "C"]

    def test_scores_decreasing(self):
        scheduler = RoundRobinScheduler()
        state = SimpleState()
        result = scheduler.compute_priority(["A", "B", "C"], state, {})
        assert result.scores["A"] > result.scores["B"] > result.scores["C"]


# ── Scheduler.should_continue ──────────────────

class TestSchedulerShouldContinue:
    def test_delegates_to_termination_policy(self):
        policy = TerminationPolicy({"max_rounds": 5})
        scheduler = RoundRobinScheduler(termination=policy)
        assert scheduler.should_continue(3, {}) is True
        assert scheduler.should_continue(5, {}) is False
