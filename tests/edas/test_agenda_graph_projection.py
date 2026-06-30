"""AgendaGraphProjection 测试。"""
import pytest
from edas.projections.agenda_graph import (
    AgendaGraphProjection,
    AgendaGraphState,
    AgendaNodeState,
    AgendaStageState,
)
from edas.types import Event, generate_event_id, now_iso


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
) -> Event:
    """创建发言事件。"""
    return make_event(
        event_type="speech",
        agent_id=agent_id,
        round_num=round_num,
        payload={"content": content},
    )


def make_round_end_event(round_num: int = 1) -> Event:
    """创建轮次结束事件。"""
    return make_event(event_type="round_end", round_num=round_num)


def make_agenda_advance_event(next_node_id: str | None = None) -> Event:
    """创建议程推进事件。"""
    payload = {}
    if next_node_id:
        payload["next_node_id"] = next_node_id
    return make_event(event_type="agenda_advance", payload=payload)


# ── 测试用例 ───────────────────────────────────

class TestAgendaGraphProjection:
    """AgendaGraphProjection 测试套件。"""

    def test_init_empty(self):
        """空初始化。"""
        proj = AgendaGraphProjection()
        state = proj.get_state()
        assert state.topic == ""
        assert state.core_question == ""
        assert state.total_nodes == 0

    def test_init_with_config(self):
        """从配置初始化。"""
        proj = AgendaGraphProjection(
            topic="自由意志",
            core_question="自由意志是否存在？",
            stages=[
                {"id": "s1", "label": "定义边界", "core_question": "什么是自由意志？"},
            ],
            nodes=[
                {"id": "n1", "question": "自由意志的定义", "parent_stage": "s1", "exploration_order": 0},
                {"id": "n2", "question": "决定论的挑战", "parent_stage": "s1", "exploration_order": 1},
            ],
        )
        state = proj.get_state()
        assert state.topic == "自由意志"
        assert state.core_question == "自由意志是否存在？"
        assert state.total_nodes == 2
        assert len(state.stages) == 1
        assert state.current_node_id == "n1"  # 自动设置第一个节点

    def test_speech_increments_rounds(self):
        """发言后，当前节点轮数增加。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
            ],
        )

        # 发言
        proj.on_event(make_speech_event("A", "测试发言"))

        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n1")
        assert node.rounds_discussed == 1

    def test_multiple_speeches(self):
        """多次发言累积轮数。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
            ],
        )

        # 多次发言
        for i in range(5):
            proj.on_event(make_speech_event(f"Agent_{i}", f"发言{i}"))

        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n1")
        assert node.rounds_discussed == 5

    def test_agenda_advance(self):
        """议程推进后，当前节点切换。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        # 初始状态
        state = proj.get_state()
        assert state.current_node_id == "n1"

        # 推进到 n2
        proj.on_event(make_agenda_advance_event("n2"))

        state = proj.get_state()
        assert state.current_node_id == "n2"

    def test_agenda_advance_auto(self):
        """自动推进到下一个节点。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1", "exploration_order": 0},
                {"id": "n2", "question": "问题2", "exploration_order": 1},
            ],
        )

        # 标记 n1 为 covered
        proj.graph.nodes["n1"].status = "covered"

        # 自动推进
        proj.on_event(make_agenda_advance_event())

        state = proj.get_state()
        assert state.current_node_id == "n2"

    def test_round_end_checks_transitions(self):
        """轮次结束时检查节点状态流转。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        # 讨论 5 轮
        for i in range(5):
            proj.on_event(make_speech_event(f"Agent_{i}", f"深度讨论内容" * 10))

        # 轮次结束
        proj.on_event(make_round_end_event())

        # 检查节点状态
        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n1")
        # 由于发言内容较长，应该被标记为 covered 或 well_covered
        assert node.status in ("covered", "well_covered")

    def test_park_node(self):
        """搁置节点。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        # 搁置 n2
        proj.on_event(make_event("agenda_park", payload={"node_id": "n2"}))

        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n2")
        assert node.status == "parked"

    def test_unpark_node(self):
        """取消搁置节点。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        # 先搁置
        proj.on_event(make_event("agenda_park", payload={"node_id": "n2"}))

        # 取消搁置
        proj.on_event(make_event("agenda_unpark", payload={"node_id": "n2"}))

        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n2")
        assert node.status == "undiscussed"

    def test_add_dynamic_node(self):
        """动态添加节点。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
            ],
        )

        # 动态添加节点
        proj.on_event(make_event(
            "agenda_add_node",
            payload={
                "id": "n2",
                "question": "新问题",
                "parent_stage": "",
                "dependencies": [],
            },
        ))

        state = proj.get_state()
        assert state.total_nodes == 2
        node = next(n for n in state.nodes if n.id == "n2")
        assert node.question == "新问题"
        assert node.dynamically_added is True

    def test_coverage_summary(self):
        """覆盖度摘要。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        state = proj.get_state()
        assert "n1" in state.coverage_summary
        assert "n2" in state.coverage_summary

    def test_progress(self):
        """讨论进度。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
                {"id": "n2", "question": "问题2"},
            ],
        )

        # 初始进度为 0
        assert proj.get_progress() == 0.0
        assert proj.is_all_covered() is False

        # 标记 n1 为 covered
        proj.graph.nodes["n1"].status = "covered"
        assert proj.get_progress() == 0.5

        # 标记 n2 为 covered
        proj.graph.nodes["n2"].status = "covered"
        assert proj.get_progress() == 1.0
        assert proj.is_all_covered() is True

    def test_current_question(self):
        """获取当前焦点问题。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "自由意志的定义"},
                {"id": "n2", "question": "决定论的挑战"},
            ],
        )

        assert proj.get_current_question() == "自由意志的定义"

    def test_exploration_strategy(self):
        """探索策略。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            exploration_strategy="depth",
        )

        assert proj.get_exploration_strategy() == "depth"

    def test_reset(self):
        """重置状态。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
            ],
        )

        # 添加一些状态
        proj.on_event(make_speech_event("A", "测试"))

        # 重置
        proj.reset()

        state = proj.get_state()
        assert state.total_nodes == 0

    def test_replay_guard(self):
        """回放保护。"""
        proj = AgendaGraphProjection(
            topic="测试",
            core_question="测试问题",
            nodes=[
                {"id": "n1", "question": "问题1"},
            ],
        )

        # 正常事件
        proj.on_event(make_speech_event("A", "发言1"))

        # 回放模式
        with proj.replay_guard():
            proj.on_event(make_speech_event("B", "发言2"))

        # 检查状态
        state = proj.get_state()
        node = next(n for n in state.nodes if n.id == "n1")
        # 两次发言都应该被处理
        assert node.rounds_discussed == 2


class TestAgendaGraphState:
    """AgendaGraphState 测试套件。"""

    def test_state_frozen(self):
        """状态不可变。"""
        state = AgendaGraphState(
            topic="测试",
            core_question="测试问题",
        )

        with pytest.raises(Exception):
            state.topic = "新主题"

    def test_state_serialization(self):
        """状态序列化。"""
        state = AgendaGraphState(
            topic="测试",
            core_question="测试问题",
            nodes=[
                AgendaNodeState(
                    id="n1",
                    question="问题1",
                    status="active",
                ),
            ],
        )

        data = state.model_dump()
        assert data["topic"] == "测试"
        assert len(data["nodes"]) == 1
