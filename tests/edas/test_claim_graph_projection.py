"""Tests for edas.projections.claim_graph — ClaimGraphProjection。

关键测试：回归测试——相同操作序列 → Projection 状态与直接操作 ClaimGraph 状态一致。
"""
import sys
from pathlib import Path

import pytest

# 添加项目根目录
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
    target_claim_id: str | None = None,
    new_claims: list[dict] | None = None,
    speech: str = "",
) -> Event:
    """创建发言事件。"""
    return Event(
        type="speech",
        agent_id=agent_id,
        round=round_num,
        payload={
            "operation": operation,
            "content": content,
            "speech": speech,
            "responds_to": responds_to,
            "target_claim_id": target_claim_id,
            "new_claims": new_claims or [],
        },
        visible_to=["*"],
    )


class TestClaimGraphProjectionBasic:
    def test_empty_state(self):
        proj = ClaimGraphProjection()
        state = proj.get_state()
        assert state.nodes == []
        assert state.focus_question is None
        # 空图谱的 novelty 默认为 1.0（无 claims = 无历史 = 全新）
        assert state.novelty_score == 1.0

    def test_reset(self):
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", operation="thesis", content="自由意志存在"))
        assert len(proj.get_state().nodes) > 0
        proj.reset()
        assert len(proj.get_state().nodes) == 0

    def test_legacy_graph_initialization(self):
        """支持从现有 ClaimGraph 初始化。"""
        graph = ClaimGraph()
        graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="测试论点"),
            author="A",
            round_num=1,
        )
        proj = ClaimGraphProjection(legacy_graph=graph)
        state = proj.get_state()
        assert len(state.nodes) == 1


class TestClaimGraphProjectionRegression:
    """回归测试：Projection 状态必须与直接操作 ClaimGraph 一致。"""

    def test_thesis_matches_legacy(self):
        """THESIS 操作一致性。"""
        # 旧系统
        old_graph = ClaimGraph()
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="自由意志存在"),
            author="A",
            round_num=1,
        )

        # 新系统
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", round_num=1, operation="thesis", content="自由意志存在"))

        old_claims = old_graph.get_all()
        new_state = proj.get_state()

        assert len(new_state.nodes) == len(old_claims)
        assert new_state.nodes[0].content == old_claims[0].content
        assert new_state.nodes[0].author == old_claims[0].author
        assert new_state.nodes[0].type == old_claims[0].type.value

    def test_rebuttal_matches_legacy(self):
        """REBUTTAL 操作一致性。"""
        # 旧系统
        old_graph = ClaimGraph()
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="论点A"),
            author="A",
            round_num=1,
        )
        thesis_id = old_graph.get_all()[0].id
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="反驳A"),
            author="B",
            round_num=2,
            responds_to=thesis_id,
            operation=ClaimType.REBUTTAL,
        )

        # 新系统
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", round_num=1, operation="thesis", content="论点A"))
        thesis_node = proj.get_state().nodes[0]
        proj._process_event(make_speech_event(
            "B", round_num=2, operation="rebuttal", content="反驳A",
            responds_to=thesis_node.id,
        ))

        old_claims = old_graph.get_all()
        new_state = proj.get_state()

        assert len(new_state.nodes) == len(old_claims)
        # 找到 rebuttal 节点
        new_rebuttal = next(n for n in new_state.nodes if n.type == "rebuttal")
        old_rebuttal = next(c for c in old_claims if c.type == ClaimType.REBUTTAL)
        assert new_rebuttal.content == old_rebuttal.content
        assert new_rebuttal.responds_to == old_rebuttal.responds_to

    def test_concession_matches_legacy(self):
        """CONCESSION 操作一致性。"""
        # 旧系统
        old_graph = ClaimGraph()
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="论点A"),
            author="A",
            round_num=1,
        )
        c1_id = old_graph.get_all()[0].id
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="反驳"),
            author="B",
            round_num=2,
            responds_to=c1_id,
            operation=ClaimType.REBUTTAL,
        )
        c2_id = old_graph.get_all()[1].id
        old_graph.add_from_new_claim_detail(
            detail=NewClaimDetail(content="承认"),
            author="A",
            round_num=3,
            responds_to=c2_id,
            operation=ClaimType.CONCESSION,
        )

        # 新系统
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点A"))
        c1 = proj.get_state().nodes[0]
        proj._process_event(make_speech_event("B", 2, operation="rebuttal", content="反驳", responds_to=c1.id))
        c2 = proj.get_state().nodes[1]
        proj._process_event(make_speech_event("A", 3, operation="concession", content="承认", responds_to=c2.id))

        old_all = old_graph.get_all()
        new_state = proj.get_state()
        assert len(new_state.nodes) == len(old_all)

    def test_new_claims_from_payload(self):
        """处理 payload 中的 new_claims 列表。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event(
            "A", 1,
            speech="我认为自由意志存在",
            new_claims=[{"content": "自由意志存在", "evidence": ["日常体验"]}],
        ))
        state = proj.get_state()
        assert len(state.nodes) >= 1

    def test_unresponded_pressure(self):
        """未回应挑战的 Agent 出现在 pressure 中。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))
        c1 = proj.get_state().nodes[0]
        proj._process_event(make_speech_event("B", 2, operation="rebuttal", content="反驳", responds_to=c1.id))

        state = proj.get_state()
        assert "A" in state.unresponded_pressure
        assert len(state.unresponded_pressure["A"]) == 1

    def test_claim_count_by_status(self):
        """count_by_status 正确统计。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点1"))
        proj._process_event(make_speech_event("B", 1, operation="thesis", content="论点2"))

        state = proj.get_state()
        assert state.claim_count_by_status.get("active", 0) >= 2 or \
               state.claim_count_by_status.get("unchallenged", 0) >= 2


class TestClaimGraphProjectionSideEffect:
    def test_round_end_triggers_advance(self):
        """round_end 事件触发 advance_all_survival。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))

        # round_end 应该推进 survival
        proj.on_event(Event(type="round_end", round=1))
        state = proj.get_state()
        assert state.nodes[0].survived_rounds >= 1

    def test_replay_guard_skips_advance(self):
        """回放时 round_end 不触发 advance。"""
        proj = ClaimGraphProjection()
        proj._process_event(make_speech_event("A", 1, operation="thesis", content="论点"))

        with proj.replay_guard():
            proj.on_event(Event(type="round_end", round=1))

        state = proj.get_state()
        # 回放模式下 side_effect 被跳过，survived_rounds 不增加
        assert state.nodes[0].survived_rounds == 0
