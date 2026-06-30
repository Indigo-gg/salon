"""回归测试 — 验证 EDAS ClaimGraphProjection 与旧 ClaimGraph 行为一致。

核心原则：相同操作序列 → 两个系统的状态必须相同。
"""
import sys
from pathlib import Path

import pytest

_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from edas.projections.claim_graph import ClaimGraphProjection
from edas.types import Event
from src.core.claim_graph import ClaimGraph
from src.core.claim_types import ClaimType, NewClaimDetail


def make_speech_event(
    agent_id: str,
    round_num: int = 1,
    operation: str | None = None,
    content: str = "",
    responds_to: str | None = None,
    speech: str = "",
) -> Event:
    return Event(
        type="speech",
        agent_id=agent_id,
        round=round_num,
        payload={
            "operation": operation,
            "content": content,
            "speech": speech,
            "responds_to": responds_to,
        },
        visible_to=["*"],
    )


class TestRegressionClaimLifecycle:
    """完整生命周期回归：thesis → rebuttal → concession。"""

    def test_full_lifecycle(self):
        # === 旧系统 ===
        old = ClaimGraph()
        # Round 1: A 提出论点
        old.add_from_new_claim_detail(
            NewClaimDetail(content="自由意志存在"), "A", 1
        )
        c1_id = old.get_all()[0].id
        # Round 2: B 反驳
        old.add_from_new_claim_detail(
            NewClaimDetail(content="决定论反驳"), "B", 2,
            responds_to=c1_id, operation=ClaimType.REBUTTAL,
        )
        c2_id = old.get_all()[1].id
        # Round 3: A 承认
        old.add_from_new_claim_detail(
            NewClaimDetail(content="承认有理"), "A", 3,
            responds_to=c2_id, operation=ClaimType.CONCESSION,
        )

        # === 新系统 ===
        new = ClaimGraphProjection()
        new._process_event(make_speech_event("A", 1, operation="thesis", content="自由意志存在"))
        nodes = new.get_state().nodes
        c1_new = nodes[0].id
        new._process_event(make_speech_event("B", 2, operation="rebuttal", content="决定论反驳", responds_to=c1_new))
        nodes = new.get_state().nodes
        c2_new = nodes[1].id
        new._process_event(make_speech_event("A", 3, operation="concession", content="承认有理", responds_to=c2_new))

        # === 验证 ===
        old_all = old.get_all()
        new_state = new.get_state()

        assert len(new_state.nodes) == len(old_all), "节点数量不一致"
        for new_node, old_claim in zip(new_state.nodes, old_all):
            assert new_node.content == old_claim.content, f"内容不一致: {new_node.id}"
            assert new_node.author == old_claim.author, f"作者不一致: {new_node.id}"
            assert new_node.type == old_claim.type.value, f"类型不一致: {new_node.id}"

    def test_multiple_theses(self):
        """多个独立论点。"""
        old = ClaimGraph()
        new = ClaimGraphProjection()

        for i, (agent, content) in enumerate([("A", "论点1"), ("B", "论点2"), ("C", "论点3")]):
            old.add_from_new_claim_detail(NewClaimDetail(content=content), agent, i + 1)
            new._process_event(make_speech_event(agent, i + 1, operation="thesis", content=content))

        old_all = old.get_all()
        new_state = new.get_state()
        assert len(new_state.nodes) == len(old_all)

    def test_rebuttal_chain(self):
        """反驳链：A → B 反驳 → A 再反驳。"""
        old = ClaimGraph()
        new = ClaimGraphProjection()

        # A 论点
        old.add_from_new_claim_detail(NewClaimDetail(content="论点"), "A", 1)
        new._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))
        c1_old = old.get_all()[0].id
        c1_new = new.get_state().nodes[0].id

        # B 反驳
        old.add_from_new_claim_detail(
            NewClaimDetail(content="反驳"), "B", 2,
            responds_to=c1_old, operation=ClaimType.REBUTTAL,
        )
        new._process_event(make_speech_event("B", 2, operation="rebuttal", content="反驳", responds_to=c1_new))
        c2_old = old.get_all()[1].id
        c2_new = new.get_state().nodes[1].id

        # A 再反驳
        old.add_from_new_claim_detail(
            NewClaimDetail(content="再反驳"), "A", 3,
            responds_to=c2_old, operation=ClaimType.REBUTTAL,
        )
        new._process_event(make_speech_event("A", 3, operation="rebuttal", content="再反驳", responds_to=c2_new))

        old_all = old.get_all()
        new_state = new.get_state()
        assert len(new_state.nodes) == len(old_all)
        # 验证反驳关系
        assert new_state.nodes[1].responds_to == c1_new
        assert new_state.nodes[2].responds_to == c2_new


class TestRegressionPressure:
    """未回应压力回归。"""

    def test_unresponded_pressure(self):
        old = ClaimGraph()
        new = ClaimGraphProjection()

        # A 论点
        old.add_from_new_claim_detail(NewClaimDetail(content="论点"), "A", 1)
        new._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))
        c1_old = old.get_all()[0].id
        c1_new = new.get_state().nodes[0].id

        # B 反驳
        old.add_from_new_claim_detail(
            NewClaimDetail(content="反驳"), "B", 2,
            responds_to=c1_old, operation=ClaimType.REBUTTAL,
        )
        new._process_event(make_speech_event("B", 2, operation="rebuttal", content="反驳", responds_to=c1_new))

        # 验证：A 应该有未回应压力
        old_pressure = old.get_unresponded_pressure("A")
        new_state = new.get_state()
        new_pressure = new_state.unresponded_pressure.get("A", [])

        assert len(new_pressure) == len(old_pressure), "未回应压力数量不一致"


class TestRegressionRoundEnd:
    """轮次结束回归。"""

    def test_advance_survival(self):
        """round_end 推进 survival。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))

        # 模拟 3 轮结束
        for r in range(1, 4):
            proj.on_event(Event(type="round_end", round=r))

        state = proj.get_state()
        assert state.nodes[0].survived_rounds == 3
