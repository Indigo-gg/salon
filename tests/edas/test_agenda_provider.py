"""AgendaProvider 测试。"""
import pytest
from edas.context.agenda_provider import AgendaProvider
from edas.projections.agenda_graph import (
    AgendaGraphProjection,
    AgendaGraphState,
    AgendaNodeState,
    AgendaStageState,
)
from edas.types import ModeState


# ── 辅助函数 ───────────────────────────────────

def make_agenda_state(
    topic: str = "自由意志",
    core_question: str = "自由意志是否存在？",
    current_node_id: str | None = None,
    nodes: list[dict] | None = None,
    stages: list[dict] | None = None,
) -> AgendaGraphState:
    """创建测试用 AgendaGraphState。"""
    node_list = []
    if nodes:
        for n in nodes:
            node_list.append(AgendaNodeState(**n))

    stage_list = []
    if stages:
        for s in stages:
            stage_list.append(AgendaStageState(**s))

    return AgendaGraphState(
        topic=topic,
        core_question=core_question,
        current_node_id=current_node_id,
        nodes=node_list,
        stages=stage_list,
    )


def make_test_state(agenda: AgendaGraphState | None = None) -> ModeState:
    """创建测试状态。"""
    class TestState(ModeState):
        agenda_graph: AgendaGraphState | None = None

    return TestState(agenda_graph=agenda)


# ── 测试用例 ───────────────────────────────────

class TestAgendaProvider:
    """AgendaProvider 测试套件。"""

    def test_no_agenda(self):
        """没有议程图时返回 None。"""
        provider = AgendaProvider()
        state = make_test_state(agenda=None)

        result = provider.inject("A", state, max_tokens=5000)
        assert result is None

    def test_empty_agenda(self):
        """空议程图。"""
        provider = AgendaProvider()
        state = make_test_state(agenda=make_agenda_state())

        result = provider.inject("A", state, max_tokens=5000)
        assert result is not None
        assert "自由意志是否存在" in result

    def test_full_format(self):
        """完整格式。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            topic="自由意志",
            core_question="自由意志是否存在？",
            current_node_id="n1",
            nodes=[
                {"id": "n1", "question": "自由意志的定义", "status": "active", "rounds_discussed": 3},
                {"id": "n2", "question": "决定论的挑战", "status": "undiscussed"},
            ],
            stages=[
                {"id": "s1", "label": "定义边界", "core_question": "什么是自由意志？", "nodes": ["n1", "n2"]},
            ],
        )
        state = make_test_state(agenda=agenda)

        result = provider.inject("A", state, max_tokens=5000)

        assert result is not None
        assert "自由意志是否存在" in result
        assert "自由意志的定义" in result
        assert "决定论的挑战" in result
        assert "定义边界" in result

    def test_brief_format(self):
        """精简格式（token 预算不足时）。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            topic="自由意志",
            core_question="自由意志是否存在？",
            current_node_id="n1",
            nodes=[
                {"id": "n1", "question": "自由意志的定义", "status": "active"},
            ],
        )
        state = make_test_state(agenda=agenda)

        # 很小的 token 预算
        result = provider.inject("A", state, max_tokens=20)

        # 应该返回精简格式或 None
        if result is not None:
            assert "自由意志是否存在" in result

    def test_current_focus(self):
        """当前焦点问题。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            current_node_id="n1",
            nodes=[
                {"id": "n1", "question": "自由意志的定义", "status": "active", "rounds_discussed": 3, "coverage_quality": "surface"},
            ],
        )
        state = make_test_state(agenda=agenda)

        result = provider.inject("A", state, max_tokens=5000)

        assert result is not None
        assert "自由意志的定义" in result
        assert "3 轮" in result

    def test_stage_status(self):
        """阶段状态。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            nodes=[
                {"id": "n1", "question": "问题1", "status": "covered", "parent_stage": "s1"},
                {"id": "n2", "question": "问题2", "status": "active", "parent_stage": "s1"},
                {"id": "n3", "question": "问题3", "status": "undiscussed", "parent_stage": "s1"},
            ],
            stages=[
                {"id": "s1", "label": "定义边界", "core_question": "什么是自由意志？", "nodes": ["n1", "n2", "n3"]},
            ],
        )
        state = make_test_state(agenda=agenda)

        result = provider.inject("A", state, max_tokens=5000)

        assert result is not None
        assert "进行中" in result
        assert "1/3" in result

    def test_progress_display(self):
        """进度显示。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            nodes=[
                {"id": "n1", "question": "问题1", "status": "covered"},
                {"id": "n2", "question": "问题2", "status": "covered"},
                {"id": "n3", "question": "问题3", "status": "undiscussed"},
            ],
        )
        state = make_test_state(agenda=agenda)

        result = provider.inject("A", state, max_tokens=5000)

        assert result is not None
        assert "67%" in result  # 2/3 ≈ 67%

    def test_node_status_icons(self):
        """节点状态图标。"""
        provider = AgendaProvider()
        agenda = make_agenda_state(
            nodes=[
                {"id": "n1", "question": "问题1", "status": "active"},
                {"id": "n2", "question": "问题2", "status": "undiscussed"},
            ],
        )
        state = make_test_state(agenda=agenda)

        result = provider.inject("A", state, max_tokens=5000)

        assert result is not None
        assert "🔵" in result  # active 节点
        assert "⚪" in result  # undiscussed 节点

    def test_priority(self):
        """优先级。"""
        provider = AgendaProvider()
        assert provider.priority == 25

    def test_coverage_format(self):
        """覆盖质量格式化。"""
        provider = AgendaProvider()

        assert provider._format_coverage("deep") == "深度覆盖"
        assert provider._format_coverage("surface") == "表面覆盖"
        assert provider._format_coverage("token") == "初步提及"
        assert provider._format_coverage("unknown") == "未知"
