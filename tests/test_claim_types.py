"""claim_types.py 的单元测试。"""
import pytest
from src.core.claim_types import (
    Claim,
    ClaimOperation,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    GroundingTag,
    IgnoreReason,
    NewClaimDetail,
)


class TestClaim:
    """Claim 模型测试。"""

    def test_create_basic_claim(self):
        """创建一个基本的 Claim。"""
        claim = Claim(
            id="claim_001",
            author="hayek",
            round_introduced=1,
            content="错配理论有机制层证据",
        )
        assert claim.id == "claim_001"
        assert claim.author == "hayek"
        assert claim.status == ClaimStatus.ACTIVE
        assert claim.epistemic_layer == EpistemicLayer.OBSERVATION
        assert claim.challenge_count == 0
        assert claim.ignore_count == 0

    def test_mark_challenged(self):
        """标记 Claim 被挑战。"""
        claim = Claim(
            id="claim_001",
            author="hayek",
            round_introduced=1,
            content="test",
            status=ClaimStatus.UNCHALLENGED,
        )
        claim.mark_challenged("claim_002")
        assert claim.status == ClaimStatus.CHALLENGED
        assert claim.challenge_count == 1
        assert "claim_002" in claim.challenged_by

    def test_mark_challenged_no_duplicate(self):
        """重复挑战不增加计数。"""
        claim = Claim(id="c1", author="a", round_introduced=1, content="test")
        claim.mark_challenged("c2")
        claim.mark_challenged("c2")
        assert claim.challenge_count == 1

    def test_mark_ignored(self):
        """标记被忽略。"""
        claim = Claim(id="c1", author="a", round_introduced=1, content="test")
        claim.mark_ignored()
        assert claim.ignore_count == 1

    def test_advance_survival(self):
        """推进存活轮数。"""
        claim = Claim(id="c1", author="a", round_introduced=1, content="test")
        assert claim.survived_rounds == 0
        claim.advance_survival()
        assert claim.survived_rounds == 1
        claim.advance_survival()
        assert claim.survived_rounds == 2

    def test_claim_serialization(self):
        """Claim 可以序列化/反序列化。"""
        claim = Claim(
            id="c1",
            author="hayek",
            round_introduced=1,
            content="test claim",
            epistemic_layer=EpistemicLayer.EXPLANATION,
            evidence=["evidence 1"],
        )
        data = claim.model_dump()
        restored = Claim(**data)
        assert restored.id == claim.id
        assert restored.content == claim.content
        assert restored.epistemic_layer == EpistemicLayer.EXPLANATION


class TestNewClaimDetail:
    """NewClaimDetail 模型测试。"""

    def test_create_basic(self):
        detail = NewClaimDetail(content="新主张")
        assert detail.content == "新主张"
        assert detail.epistemic_layer == EpistemicLayer.OBSERVATION
        assert detail.evidence == []
        assert detail.depends_on == []

    def test_with_all_fields(self):
        detail = NewClaimDetail(
            content="可证伪性是科学性的必要条件",
            epistemic_layer=EpistemicLayer.JUSTIFICATION,
            evidence=["波普尔的论述"],
            depends_on=["claim_001"],
        )
        assert detail.epistemic_layer == EpistemicLayer.JUSTIFICATION
        assert len(detail.evidence) == 1
        assert len(detail.depends_on) == 1


class TestClaimOperation:
    """ClaimOperation 模型测试。"""

    def test_rebuttal_operation(self):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="事后追认使理论丧失区分能力",
            evidence=["具体案例"],
        )
        assert op.operation == ClaimType.REBUTTAL
        assert op.target_claim_id == "claim_001"
        assert op.ignore_reason is None

    def test_ignore_operation(self):
        op = ClaimOperation(
            target_claim_id="claim_005",
            operation=ClaimType.IGNORE,
            core_argument="此论点与当前讨论无关",
            ignore_reason=IgnoreReason.IRRELEVANT,
        )
        assert op.operation == ClaimType.IGNORE
        assert op.ignore_reason == IgnoreReason.IRRELEVANT

    def test_thesis_with_new_claims(self):
        op = ClaimOperation(
            operation=ClaimType.THESIS,
            core_argument="环境错配是现代焦虑的根源",
            new_claims=[
                NewClaimDetail(content="多巴胺系统与现代环境不匹配", epistemic_layer=EpistemicLayer.OBSERVATION),
                NewClaimDetail(content="应引入社区信任网络", epistemic_layer=EpistemicLayer.EXPLOITATION),
            ],
        )
        assert len(op.new_claims) == 2
        assert op.new_claims[0].epistemic_layer == EpistemicLayer.OBSERVATION
