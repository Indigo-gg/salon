"""Tests for edas.runtime — AgentRuntime。"""
import sys
from pathlib import Path

import pytest

_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from edas.actions import ActionSpace
from edas.context.assembler import ContextAssembler
from edas.context.provider import ContextProvider
from edas.events import EventStream
from edas.modes.salon import SalonState
from edas.projections.base import Projection
from edas.projections.claim_graph import ClaimGraphProjection, ClaimGraphState
from edas.projections.memory import MemoryProjection, MemoryState
from edas.runtime import AgentRuntime, RunResult, StateBuilder
from edas.scheduler import PressureScheduler, TerminationPolicy
from edas.types import ActionDef, ModeState


# ── 测试用组件 ─────────────────────────────────

class MockProvider(ContextProvider):
    priority = 0
    def inject(self, agent_id, state, max_tokens):
        return f"你是 {agent_id}，请发言。"


def make_test_action_space():
    actions = [
        ActionDef(type="speak", description="发言", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
        ActionDef(type="idle", description="不行动", params_schema={"type": "object"}),
    ]
    return ActionSpace(actions)


def make_test_runtime():
    """创建测试用 Runtime（无 LLM）。"""
    event_stream = EventStream()
    cg_proj = ClaimGraphProjection()
    mem_proj = MemoryProjection()
    projections = {"claim_graph": cg_proj, "memory": mem_proj}

    action_space = make_test_action_space()
    termination = TerminationPolicy({"max_rounds": 3})
    scheduler = PressureScheduler(termination=termination)

    assembler = ContextAssembler()
    assembler.register(MockProvider())

    state_builder = StateBuilder(projections)

    return AgentRuntime(
        event_stream=event_stream,
        projections=projections,
        action_space=action_space,
        scheduler=scheduler,
        context_assembler=assembler,
        state_builder=state_builder,
        llm_client=None,  # 无 LLM，使用模拟
        token_budget=8000,
    )


# ── 测试 ───────────────────────────────────────

class TestStateBuilder:
    def test_build_returns_salon_state(self):
        cg = ClaimGraphProjection()
        mem = MemoryProjection()
        builder = StateBuilder({"claim_graph": cg, "memory": mem})
        state = builder.build()
        assert isinstance(state, SalonState)
        assert isinstance(state.claim_graph, ClaimGraphState)
        assert isinstance(state.memory, MemoryState)


class TestAgentRuntimeInit:
    def test_subscribes_projections(self):
        runtime = make_test_runtime()
        # Projections 应该被注册到 EventStream
        assert len(runtime.event_stream._subscribers) == 2

    def test_initial_state(self):
        runtime = make_test_runtime()
        assert runtime.round == 0
        assert runtime._transcript == []


class TestAgentRuntimeRun:
    def test_run_completes(self):
        """无 LLM 时，Runtime 应该能跑完（使用模拟动作）。"""
        runtime = make_test_runtime()
        result = runtime.run("测试话题", ["A", "B"])
        assert isinstance(result, RunResult)
        assert result.total_rounds > 0
        assert result.topic == "测试话题"

    def test_run_generates_events(self):
        runtime = make_test_runtime()
        result = runtime.run("测试话题", ["A", "B"])
        # 应该有 session_start + 多轮 speech/round_end + session_end
        events = runtime.event_stream.query()
        assert any(e.type == "session_start" for e in events)
        assert any(e.type == "session_end" for e in events)
        assert any(e.type == "round_end" for e in events)

    def test_run_respects_max_rounds(self):
        runtime = make_test_runtime()
        runtime.scheduler.termination = TerminationPolicy({"max_rounds": 2})
        result = runtime.run("话题", ["A"])
        assert result.total_rounds <= 2

    def test_run_updates_projections(self):
        runtime = make_test_runtime()
        runtime.run("话题", ["A", "B"])
        # MemoryProjection 应该有消息
        mem_state = runtime.projections["memory"].get_state()
        assert len(mem_state.recent_messages) > 0


class TestRunResult:
    def test_create(self):
        r = RunResult(topic="test", agents=["A"])
        assert r.topic == "test"
        assert r.total_rounds == 0
        assert r.rounds == []
