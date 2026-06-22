"""claim_extractor.py 的单元测试。"""
import pytest
from src.agents.base import SpeechOutput
from src.core.claim_types import ClaimType, EpistemicLayer
from src.core.claim_extractor import (
    _extract_core_argument,
    extract_claim_operation,
    build_claim_from_operation,
)


class TestExtractCoreArgument:
    """核心论点提取测试。"""

    def test_basic_extraction(self):
        result = _extract_core_argument("错配理论在机制层面有证据支撑。这很重要。")
        assert "错配理论" in result

    def test_strips_polite_prefix(self):
        result = _extract_core_argument("说得很好，但问题可能更深。错配理论有缺陷。")
        assert not result.startswith("说得很好")
        assert "错配理论" in result or "问题" in result

    def test_empty_speech(self):
        result = _extract_core_argument("")
        assert "未提供" in result

    def test_truncation(self):
        long_text = "这是一段很长的发言。" * 20
        result = _extract_core_argument(long_text, max_len=50)
        assert len(result) <= 55  # 50 + "…"


class TestExtractClaimOperation:
    """从 SpeechOutput 提取 ClaimOperation 测试。"""

    def test_basic_thesis(self):
        output = SpeechOutput(
            speech="我认为错配理论有机制层证据支撑。",
            speech_type="Thesis",
            mentions=[],
        )
        op = extract_claim_operation(output, "hayek", 1)
        assert op.operation == ClaimType.THESIS
        assert "错配理论" in op.core_argument

    def test_dissent_maps_to_rebuttal(self):
        output = SpeechOutput(
            speech="事后追认使理论丧失区分能力。",
            speech_type="Dissent",
            mentions=["费彤"],
            target_claim="费彤: 错配理论有解释力",
        )
        op = extract_claim_operation(output, "marx", 2)
        assert op.operation == ClaimType.REBUTTAL

    def test_extend_maps_to_extension(self):
        output = SpeechOutput(
            speech="在此基础上，我想补充一个维度。",
            speech_type="Extend",
        )
        op = extract_claim_operation(output, "hayek", 3)
        assert op.operation == ClaimType.EXTENSION

    def test_concede_maps_to_concession(self):
        output = SpeechOutput(
            speech="我承认这个论点有道理。",
            speech_type="Concede",
            stance_update="我修正了之前的立场",
        )
        op = extract_claim_operation(output, "hayek", 4)
        assert op.operation == ClaimType.CONCESSION

    def test_with_operation_field(self):
        """SpeechOutput 直接提供 operation 时优先使用。"""
        output = SpeechOutput(
            speech="反驳：这个论点有问题。",
            speech_type="Extend",  # Phase1 说 Extend
            operation="rebuttal",  # 但 Phase2 填了 rebuttal
        )
        op = extract_claim_operation(output, "marx", 2)
        # operation 字段优先
        assert op.operation == ClaimType.REBUTTAL

    def test_with_responds_to(self):
        """SpeechOutput 直接提供 responds_to。"""
        output = SpeechOutput(
            speech="对此反驳。",
            speech_type="Dissent",
            responds_to="claim_003",
        )
        op = extract_claim_operation(output, "marx", 2)
        assert op.target_claim_id == "claim_003"

    def test_with_new_claims(self):
        """SpeechOutput 包含 new_claims。"""
        output = SpeechOutput(
            speech="提出一个新论点。",
            speech_type="Thesis",
            new_claims=[
                {
                    "content": "多巴胺系统不匹配",
                    "epistemic_layer": "observation",
                    "evidence": ["神经科学数据"],
                },
            ],
        )
        op = extract_claim_operation(output, "hayek", 1)
        assert len(op.new_claims) == 1
        assert op.new_claims[0].content == "多巴胺系统不匹配"

    def test_ignore_with_reason(self):
        """ignore 操作需要理由。"""
        output = SpeechOutput(
            speech="这个论点与讨论无关。",
            speech_type="Dissent",
            operation="ignore",
            responds_to="claim_005",
            ignore_reason="irrelevant",
        )
        op = extract_claim_operation(output, "hayek", 3)
        assert op.operation == ClaimType.IGNORE
        assert op.ignore_reason is not None


class TestBuildClaimFromOperation:
    """从 ClaimOperation 构建 Claim 测试。"""

    def test_build_claim(self):
        from src.core.claim_types import ClaimOperation
        op = ClaimOperation(
            target_claim_id="claim_001",
            operation=ClaimType.REBUTTAL,
            core_argument="事后追认有问题",
            evidence=["案例"],
        )
        claim = build_claim_from_operation(op, "marx", 2)
        assert claim.author == "marx"
        assert claim.round_introduced == 2
        assert claim.type == ClaimType.REBUTTAL
        assert claim.responds_to == "claim_001"
        assert claim.content == "事后追认有问题"
