"""claim_graph.py 的单元测试。"""
import json
import tempfile
from pathlib import Path

import pytest
from src.core.claim_types import (
    Claim,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    NewClaimDetail,
)
from src.core.claim_graph import ClaimGraph


@pytest.fixture
def graph() -> ClaimGraph:
    return ClaimGraph()


@pytest.fixture
def sample_claim() -> Claim:
    return Claim(
        id="",
        author="hayek",
        round_introduced=1,
        content="错配理论有机制层证据",
        epistemic_layer=EpistemicLayer.OBSERVATION,
    )


class TestClaimGraphBasic:
    """基本增删改查测试。"""

    def test_add_claim(self, graph: ClaimGraph, sample_claim: Claim):
        cid = graph.add_claim(sample_claim)
        assert cid.startswith("claim_")
        assert graph.get_by_id(cid) is not None

    def test_auto_increment_id(self, graph: ClaimGraph):
        c1 = Claim(id="", author="a", round_introduced=1, content="claim 1")
        c2 = Claim(id="", author="b", round_introduced=1, content="claim 2")
        id1 = graph.add_claim(c1)
        id2 = graph.add_claim(c2)
        assert id1 != id2

    def test_get_nonexistent(self, graph: ClaimGraph):
        assert graph.get_by_id("nonexistent") is None

    def test_get_all(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="a", round_introduced=1, content="c1"))
        graph.add_claim(Claim(id="", author="b", round_introduced=2, content="c2"))
        assert len(graph.get_all()) == 2

    def test_get_by_author(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="hayek", round_introduced=1, content="c1"))
        graph.add_claim(Claim(id="", author="marx", round_introduced=1, content="c2"))
        graph.add_claim(Claim(id="", author="hayek", round_introduced=2, content="c3"))
        hayek_claims = graph.get_by_author("hayek")
        assert len(hayek_claims) == 2


class TestClaimGraphStatus:
    """状态查询测试。"""

    def test_get_active(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="a", round_introduced=1, content="c1", status=ClaimStatus.ACTIVE))
        graph.add_claim(Claim(id="", author="b", round_introduced=1, content="c2", status=ClaimStatus.ABANDONED))
        assert len(graph.get_active()) == 1

    def test_get_unchallenged(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="a", round_introduced=1, content="c1", status=ClaimStatus.UNCHALLENGED))
        graph.add_claim(Claim(id="", author="b", round_introduced=1, content="c2", status=ClaimStatus.ACTIVE))
        assert len(graph.get_unchallenged()) == 1

    def test_count_by_status(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="a", round_introduced=1, content="c1", status=ClaimStatus.ACTIVE))
        graph.add_claim(Claim(id="", author="b", round_introduced=1, content="c2", status=ClaimStatus.ACTIVE))
        graph.add_claim(Claim(id="", author="c", round_introduced=1, content="c3", status=ClaimStatus.CONSENSUS))
        counts = graph.count_by_status()
        assert counts["active"] == 2
        assert counts["consensus"] == 1


class TestClaimGraphRelations:
    """关系和状态流转测试。"""

    def test_rebuttal_marks_target_challenged(self, graph: ClaimGraph):
        # 先添加一个 Claim
        cid1 = graph.add_claim(Claim(
            id="", author="hayek", round_introduced=1,
            content="错配理论有证据", status=ClaimStatus.UNCHALLENGED,
        ))
        # 添加一个反驳
        cid2 = graph.add_claim(Claim(
            id="", author="marx", round_introduced=2,
            content="事后追认使理论丧失区分能力",
            type=ClaimType.REBUTTAL,
            responds_to=cid1,
        ))
        # 检查目标状态变化
        target = graph.get_by_id(cid1)
        assert target.status == ClaimStatus.CHALLENGED
        assert target.challenge_count == 1
        assert cid2 in target.challenged_by

    def test_extension_increases_support(self, graph: ClaimGraph):
        cid1 = graph.add_claim(Claim(id="", author="a", round_introduced=1, content="base"))
        graph.add_claim(Claim(
            id="", author="b", round_introduced=2,
            content="extension",
            type=ClaimType.EXTENSION,
            responds_to=cid1,
        ))
        assert graph.get_by_id(cid1).support_count == 1

    def test_get_children(self, graph: ClaimGraph):
        cid1 = graph.add_claim(Claim(id="", author="a", round_introduced=1, content="parent"))
        cid2 = graph.add_claim(Claim(
            id="", author="b", round_introduced=2,
            content="child",
            type=ClaimType.REBUTTAL,
            responds_to=cid1,
        ))
        children = graph.get_children(cid1)
        assert len(children) == 1
        assert children[0].id == cid2


class TestClaimGraphLifecycle:
    """生命周期测试。"""

    def test_advance_all_survival(self, graph: ClaimGraph):
        cid = graph.add_claim(Claim(id="", author="a", round_introduced=1, content="test"))
        graph.advance_all_survival()
        graph.advance_all_survival()
        claim = graph.get_by_id(cid)
        assert claim.survived_rounds == 2

    def test_consensus_promotion(self, graph: ClaimGraph):
        """存活 4 轮且未被挑战 → 晋升为共识。"""
        cid = graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="uncontested claim",
            status=ClaimStatus.UNCHALLENGED,
            challenge_count=0,
        ))
        for _ in range(5):
            graph.advance_all_survival()
        assert graph.get_by_id(cid).status == ClaimStatus.CONSENSUS

    def test_no_consensus_if_challenged(self, graph: ClaimGraph):
        """被挑战的 Claim 不会晋升为共识。"""
        cid = graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="challenged claim",
            status=ClaimStatus.CHALLENGED,
            challenge_count=1,
        ))
        for _ in range(5):
            graph.advance_all_survival()
        assert graph.get_by_id(cid).status != ClaimStatus.CONSENSUS

    def test_mark_ignored_auto_prune(self, graph: ClaimGraph):
        """被忽略 3 次后自动剪枝。"""
        cid = graph.add_claim(Claim(id="", author="a", round_introduced=1, content="bad claim"))
        graph.mark_ignored(cid)
        graph.mark_ignored(cid)
        assert graph.get_by_id(cid).status == ClaimStatus.ACTIVE
        graph.mark_ignored(cid)
        assert graph.get_by_id(cid).status == ClaimStatus.IGNORED

    def test_check_abandoned(self, graph: ClaimGraph):
        """超过阈轮未回应挑战 → 标记为 abandoned。"""
        cid = graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="unanswered",
            status=ClaimStatus.CHALLENGED,
            last_response_round=3,
        ))
        abandoned = graph.check_abandoned(current_round=7, threshold=3)
        assert len(abandoned) == 1
        assert graph.get_by_id(cid).status == ClaimStatus.ABANDONED


class TestClaimGraphPersistence:
    """持久化测试。"""

    def test_save_and_load(self, graph: ClaimGraph):
        graph.add_claim(Claim(id="", author="a", round_introduced=1, content="c1"))
        graph.add_claim(Claim(id="", author="b", round_introduced=2, content="c2"))

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "claims.json"
            graph.save_to_file(path)
            assert path.exists()

            loaded = ClaimGraph.load_from_file(path)
            assert len(loaded.get_all()) == 2
            assert loaded.get_all()[0].content == "c1"

    def test_load_nonexistent(self):
        graph = ClaimGraph.load_from_file("/nonexistent/path.json")
        assert len(graph.get_all()) == 0


class TestClaimGraphAddFromNewClaimDetail:
    """从 NewClaimDetail 创建 Claim 测试。"""

    def test_add_from_detail(self, graph: ClaimGraph):
        detail = NewClaimDetail(
            content="新论点",
            epistemic_layer=EpistemicLayer.EXPLANATION,
            evidence=["证据1"],
        )
        cid = graph.add_from_new_claim_detail(
            detail=detail,
            author="hayek",
            round_num=3,
        )
        claim = graph.get_by_id(cid)
        assert claim.content == "新论点"
        assert claim.epistemic_layer == EpistemicLayer.EXPLANATION
        assert claim.author == "hayek"
        assert claim.round_introduced == 3


class TestClaimGraphTopology:
    """拓扑摘要测试。"""

    def test_topology_summary_empty(self, graph: ClaimGraph):
        summary = graph.build_topology_summary()
        assert "暂无论点" in summary

    def test_topology_summary_with_claims(self, graph: ClaimGraph):
        graph.add_claim(Claim(
            id="", author="hayek", round_introduced=1,
            content="错配理论有证据", status=ClaimStatus.ACTIVE,
        ))
        graph.add_claim(Claim(
            id="", author="marx", round_introduced=2,
            content="事后追认有问题",
            type=ClaimType.REBUTTAL,
            responds_to="claim_001",
            status=ClaimStatus.CHALLENGED,
        ))
        summary = graph.build_topology_summary()
        assert "claim_001" in summary
        assert "claim_002" in summary
