"""claim_validator.py 的单元测试。"""
import pytest
from src.core.claim_types import (
    Claim,
    ClaimOperation,
    ClaimStatus,
    ClaimType,
    GroundingTag,
    IgnoreReason,
)
from src.core.claim_graph import ClaimGraph
from src.core.claim_validator import ClaimValidator


@pytest.fixture
def validator() -> ClaimValidator:
    return ClaimValidator()


@pytest.fixture
def graph_with_claims() -> ClaimGraph:
    graph = ClaimGraph()
    graph.add_claim(Claim(
        id="", author="hayek", round_introduced=1,
        content="错配理论有机制层证据",
        status=ClaimStatus.ACTIVE,
    ))
    return graph


class TestRespondsToExistence:
    """responds_to 目标存在性检查。"""

    def test_valid_target(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="反驳：事后追认使理论丧失区分能力",
        )
        result = validator.validate(op, graph_with_claims)
        # 目标存在，不应有此警告
        existence_warnings = [w for w in result.warnings if "不存在" in w]
        assert len(existence_warnings) == 0

    def test_nonexistent_target(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_999",
            operation=ClaimType.REBUTTAL,
            core_argument="反驳某个不存在的论点",
        )
        result = validator.validate(op, graph_with_claims)
        assert result.has_warnings
        assert any("不存在" in w for w in result.warnings)

    def test_no_target_is_ok(self, validator, graph_with_claims):
        op = ClaimOperation(
            operation=ClaimType.THESIS,
            core_argument="提出一个全新主张",
        )
        result = validator.validate(op, graph_with_claims)
        existence_warnings = [w for w in result.warnings if "不存在" in w]
        assert len(existence_warnings) == 0


class TestOperationConsistency:
    """operation 一致性检查。"""

    def test_rebuttal_with_negation_signal(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="这个论点恰恰相反，错配理论无法解释个体差异",
        )
        result = validator.validate(op, graph_with_claims)
        negation_warnings = [w for w in result.warnings if "否定" in w or "质疑" in w]
        assert len(negation_warnings) == 0

    def test_rebuttal_without_negation_signal(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="我想从另一个角度来看这个问题",
        )
        result = validator.validate(op, graph_with_claims)
        assert result.has_warnings
        assert any("否定" in w or "质疑" in w for w in result.warnings)

    def test_negation_keywords_zh(self, validator):
        """中文否定关键词检测。"""
        assert validator._contains_negation_signal("但是这个论点有问题")
        assert validator._contains_negation_signal("恰恰相反，我认为")
        assert validator._contains_negation_signal("这个观点站不住")
        assert validator._contains_negation_signal("反驳：你说的不对")

    def test_negation_keywords_en(self, validator):
        """英文否定关键词检测。"""
        assert validator._contains_negation_signal("However, this is incorrect")
        assert validator._contains_negation_signal("But I disagree because")
        assert not validator._contains_negation_signal("I agree with this point")


class TestConcessionValidation:
    """concession 操作校验。"""

    def test_concession_needs_target(self, validator, graph_with_claims):
        op = ClaimOperation(
            operation=ClaimType.CONCESSION,
            core_argument="我承认你说的有道理",
        )
        result = validator.validate(op, graph_with_claims)
        assert result.has_warnings
        assert any("responds_to" in w for w in result.warnings)

    def test_concession_with_target_is_ok(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.CONCESSION,
            core_argument="我承认你说的有道理",
        )
        result = validator.validate(op, graph_with_claims)
        target_warnings = [w for w in result.warnings if "responds_to" in w]
        assert len(target_warnings) == 0


class TestIgnoreValidation:
    """ignore 操作校验。"""

    def test_ignore_needs_reason(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.IGNORE,
            core_argument="这个论点不值得回应",
        )
        result = validator.validate(op, graph_with_claims)
        assert result.has_warnings
        assert any("ignore_reason" in w for w in result.warnings)

    def test_ignore_with_reason_is_ok(self, validator, graph_with_claims):
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.IGNORE,
            core_argument="这个论点不值得回应",
            ignore_reason=IgnoreReason.TRIVIAL,
        )
        result = validator.validate(op, graph_with_claims)
        reason_warnings = [w for w in result.warnings if "ignore_reason" in w]
        assert len(reason_warnings) == 0


class TestApplyToClaim:
    """标签应用测试。"""

    def test_apply_needs_review_tag(self, validator):
        from src.core.claim_validator import ValidationResult
        claim = Claim(id="c1", author="a", round_introduced=1, content="test")
        result = ValidationResult()
        result.add_warning("test warning")
        validator.apply_to_claim(claim, result)
        assert claim.grounding == GroundingTag.NEEDS_REVIEW

    def test_no_tag_if_valid(self, validator):
        from src.core.claim_validator import ValidationResult
        claim = Claim(id="c1", author="a", round_introduced=1, content="test")
        result = ValidationResult()
        validator.apply_to_claim(claim, result)
        assert claim.grounding is None


class TestEmbeddingSimilarity:
    """Embedding 相似度测试（使用 mock embedding）。"""

    def test_similarity_check_with_mock_embedding(self):
        """使用 mock embedding 函数测试相似度检查。"""
        def mock_embedding(text: str) -> list[float]:
            # 简单的 mock：相同内容返回相同向量
            if "错配" in text:
                return [1.0, 0.0, 0.0]
            return [0.0, 1.0, 0.0]

        validator = ClaimValidator(
            embedding_fn=mock_embedding,
            similarity_threshold=0.5,
        )

        graph = ClaimGraph()
        graph.add_claim(Claim(
            id="", author="a", round_introduced=1,
            content="错配理论有证据",
        ))

        # 语义相关 → 通过
        op_related = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="反驳错配理论的证据不足",
        )
        result = validator.validate(op_related, graph)
        sim_warnings = [w for w in result.warnings if "相似度" in w]
        assert len(sim_warnings) == 0

        # 语义不相关 → 警告
        op_unrelated = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="量子力学的不确定性原理",
        )
        result = validator.validate(op_unrelated, graph)
        assert any("相似度" in w for w in result.warnings)
