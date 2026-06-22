"""epistemic_tagger.py 的单元测试。"""
import pytest
from src.core.claim_types import (
    Claim,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    GroundingTag,
)
from src.core.claim_graph import ClaimGraph
from src.core.epistemic_tagger import EpistemicTagger


@pytest.fixture
def tagger() -> EpistemicTagger:
    return EpistemicTagger()


@pytest.fixture
def graph() -> ClaimGraph:
    return ClaimGraph()


class TestObservationLayer:
    """observation 层不需要依赖。"""

    def test_observation_always_verified(self, tagger, graph):
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="某村药物发放率达标",
            epistemic_layer=EpistemicLayer.OBSERVATION,
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.VERIFIED
        assert claim.grounding == GroundingTag.VERIFIED


class TestExplanationLayer:
    """explanation 层依赖 observation。"""

    def test_explanation_with_observation_dep(self, tagger, graph):
        # 先添加一个 observation
        graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="某现象",
            epistemic_layer=EpistemicLayer.OBSERVATION,
        ))
        # explanation 依赖 observation
        claim = Claim(
            id="c2", author="a", round_introduced=2,
            content="该现象的原因是...",
            epistemic_layer=EpistemicLayer.EXPLANATION,
            depends_on=["claim_001"],
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.VERIFIED

    def test_explanation_without_dep_is_unverified(self, tagger, graph):
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="抽象解释",
            epistemic_layer=EpistemicLayer.EXPLANATION,
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.UNVERIFIED

    def test_explanation_with_same_author_observation(self, tagger, graph):
        """同作者的 observation 存在时，即使没有显式 depends_on 也通过。"""
        graph.add_claim(Claim(
            id="", author="hayek", round_introduced=1,
            content="某现象",
            epistemic_layer=EpistemicLayer.OBSERVATION,
        ))
        claim = Claim(
            id="c2", author="hayek", round_introduced=2,
            content="解释该现象",
            epistemic_layer=EpistemicLayer.EXPLANATION,
            # 没有 depends_on，但同作者有 observation
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.VERIFIED


class TestExploitationLayer:
    """exploitation 层依赖 explanation。"""

    def test_exploitation_without_explanation_is_unverified(self, tagger, graph):
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="操作化方法",
            epistemic_layer=EpistemicLayer.EXPLOITATION,
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.UNVERIFIED


class TestJustificationLayer:
    """justification 层依赖 explanation 或 exploitation。"""

    def test_justification_without_dep_is_lacking(self, tagger, graph):
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="理论支撑",
            epistemic_layer=EpistemicLayer.JUSTIFICATION,
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.LACKING_GROUNDING

    def test_justification_with_explanation_dep(self, tagger, graph):
        graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="解释",
            epistemic_layer=EpistemicLayer.EXPLANATION,
        ))
        claim = Claim(
            id="c2", author="a", round_introduced=2,
            content="理论支撑",
            epistemic_layer=EpistemicLayer.JUSTIFICATION,
            depends_on=["claim_001"],
        )
        tag = tagger.tag(claim, graph)
        assert tag == GroundingTag.VERIFIED


class TestNonBlocking:
    """核心原则：标签只做标注，不阻断。"""

    def test_tagger_never_raises(self, tagger, graph):
        """无论什么情况，tagger 都不应该 raise。"""
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="无根之木",
            epistemic_layer=EpistemicLayer.JUSTIFICATION,
        )
        # 不应抛出异常
        tag = tagger.tag(claim, graph)
        assert tag is not None  # 总是会返回一个 tag

    def test_tag_is_always_set(self, tagger, graph):
        """tag 总是被设置到 claim 上。"""
        claim = Claim(
            id="c1", author="a", round_introduced=1,
            content="test",
            epistemic_layer=EpistemicLayer.EXPLANATION,
        )
        tagger.tag(claim, graph)
        assert claim.grounding is not None
