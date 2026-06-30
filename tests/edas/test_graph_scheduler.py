"""GraphScheduler 测试。"""
import pytest
from edas.projections.agenda_graph import AgendaGraphProjection, AgendaGraphState
from edas.projections.claim_graph import ClaimGraphProjection, ClaimGraphState
from edas.projections.memory import MemoryProjection, MemoryState
from edas.scheduler import GraphScheduler, TerminationPolicy
from edas.types import Event, ModeState, generate_event_id, now_iso


# ── 辅助函数 ───────────────────────────────────

def make_event(
    event_type: str = "speech",
    agent_id: str = "A",
    round_num: int = 1,
    payload: dict | None = None,
) -> Event:
    """创建测试事件。"""
    return Event(
        id=generate_event_id(),
        round=round_num,
        agent_id=agent_id,
        type=event_type,
        payload=payload or {},
        visible_to=["*"],
        timestamp=now_iso(),
    )


def make_speech_event(
    agent_id: str = "A",
    content: str = "测试发言",
    round_num: int = 1,
    operation: str | None = None,
    responds_to: str | None = None,
) -> Event:
    """创建发言事件。"""
    payload = {"content": content}
    if operation:
        payload["operation"] = operation
    if responds_to:
        payload["responds_to"] = responds_to
    return make_event(
        event_type="speech",
        agent_id=agent_id,
        round_num=round_num,
        payload=payload,
    )


def make_test_state(
    claim_graph: ClaimGraphState | None = None,
    agenda_graph: AgendaGraphState | None = None,
    memory: MemoryState | None = None,
) -> ModeState:
    """创建测试状态。"""
    class TestState(ModeState):
        claim_graph: ClaimGraphState | None = None
        agenda_graph: AgendaGraphState | None = None
        memory: MemoryState | None = None

    return TestState(
        claim_graph=claim_graph,
        agenda_graph=agenda_graph,
        memory=memory,
    )


# ── 测试用例 ───────────────────────────────────

class TestGraphScheduler:
    """GraphScheduler 测试套件。"""

    def test_basic_priority(self):
        """基础优先级计算。"""
        scheduler = GraphScheduler()
        agents = ["A", "B", "C"]
        state = make_test_state()

        result = scheduler.compute_priority(agents, state, {})

        # 所有 Agent 都应该有分数
        assert len(result.ranked_ids) == 3
        assert all(aid in result.scores for aid in agents)

    def test_silence_priority(self):
        """沉默轮次影响优先级。"""
        scheduler = GraphScheduler()
        agents = ["A", "B"]

        # 没有记忆数据时，随机扰动决定顺序
        state = make_test_state()
        result = scheduler.compute_priority(agents, state, {})

        # 验证所有 Agent 都有分数
        assert len(result.ranked_ids) == 2
        assert all(aid in result.scores for aid in agents)

    def test_challenge_priority(self):
        """未回应挑战影响优先级。"""
        scheduler = GraphScheduler()
        agents = ["A", "B"]

        # 创建 ClaimGraph 状态，A 有未回应挑战
        cg_state = ClaimGraphState(
            nodes=[],
            focus_question=None,
            novelty_score=0.5,
            unresponded_pressure={"A": ["claim_1", "claim_2"]},
        )
        state = make_test_state(claim_graph=cg_state)

        result = scheduler.compute_priority(agents, state, {})

        # A 有挑战，应该优先级更高
        assert result.ranked_ids[0] == "A"

    def test_question_owner_priority(self):
        """问题提出者优先级。"""
        scheduler = GraphScheduler()
        agents = ["A", "B"]

        # 创建 ClaimGraph 状态，A 是焦点问题的提出者
        from edas.projections.claim_graph import ClaimNodeState
        cg_state = ClaimGraphState(
            nodes=[
                ClaimNodeState(
                    id="q1",
                    author="A",
                    content="问题1",
                    type="QUESTION",
                    status="ACTIVE",
                ),
            ],
            focus_question="q1",
            novelty_score=0.5,
        )
        state = make_test_state(claim_graph=cg_state)

        result = scheduler.compute_priority(agents, state, {})

        # A 是问题提出者，应该有额外加分
        assert result.scores["A"] > result.scores["B"]

    def test_should_continue_max_rounds(self):
        """最大轮次终止。"""
        termination = TerminationPolicy({"max_rounds": 10})
        scheduler = GraphScheduler(termination=termination)

        assert scheduler.should_continue(5, {}) is True
        assert scheduler.should_continue(10, {}) is False

    def test_should_continue_novelty(self):
        """新颖度终止。"""
        termination = TerminationPolicy({"novelty_threshold": 0.2})
        scheduler = GraphScheduler(termination=termination)

        # 创建 ClaimGraph 状态，新颖度低
        cg = ClaimGraphProjection()
        cg_state = ClaimGraphState(
            nodes=[],
            focus_question=None,
            novelty_score=0.1,
        )

        # Mock projection
        class MockProjection:
            def get_state(self):
                return cg_state

        projections = {"claim_graph": MockProjection()}

        assert scheduler.should_continue(10, projections) is False

    def test_should_continue_agenda_all_covered(self):
        """议程图终止：所有节点已覆盖。"""
        scheduler = GraphScheduler()

        # 创建 AgendaGraphProjection mock
        from edas.projections.agenda_graph import AgendaGraphProjection, AgendaNodeState

        # 创建一个真实的 AgendaGraphProjection
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1", "status": "covered"},
                {"id": "n2", "question": "问题2", "status": "well_covered"},
            ],
        )

        projections = {"agenda_graph": proj}

        # 验证所有节点已覆盖
        assert proj.is_all_covered() is True

        # 检查终止条件
        # 注意：需要满足 min_rounds 条件
        termination = TerminationPolicy({"min_rounds": 5})
        scheduler_with_termination = GraphScheduler(termination=termination)

        # round_num=10 > min_rounds=5，且所有节点已覆盖
        assert scheduler_with_termination.should_continue(10, projections) is False

    def test_priority_result_structure(self):
        """PriorityResult 结构正确。"""
        scheduler = GraphScheduler()
        agents = ["A", "B", "C"]
        state = make_test_state()

        result = scheduler.compute_priority(agents, state, {})

        assert hasattr(result, "ranked_ids")
        assert hasattr(result, "scores")
        assert hasattr(result, "skip_ids")
        assert len(result.ranked_ids) == 3


class TestTerminationPolicy:
    """TerminationPolicy 测试套件。"""

    def test_default_config(self):
        """默认配置。"""
        policy = TerminationPolicy()
        assert policy.min_rounds == 0
        assert policy.max_rounds == 999999
        assert policy.novelty_threshold is None

    def test_max_rounds(self):
        """最大轮次。"""
        policy = TerminationPolicy({"max_rounds": 50})
        cont, reason = policy.should_continue(49, {})
        assert cont is True

        cont, reason = policy.should_continue(50, {})
        assert cont is False

    def test_min_rounds(self):
        """最小轮次。"""
        policy = TerminationPolicy({"min_rounds": 10})
        cont, reason = policy.should_continue(5, {})
        assert cont is True

        cont, reason = policy.should_continue(15, {})
        # 15 > min_rounds，继续检查其他条件
        # 由于没有其他条件，应该返回 True
        assert cont is True
