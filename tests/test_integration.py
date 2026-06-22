"""GMARA 架构端到端集成测试。

测试完整的 Claim 生命周期：
SpeechOutput → ClaimExtractor → ClaimValidator → EpistemicTagger → ClaimGraph
"""
import pytest
from src.agents.base import SpeechOutput
from src.core.claim_types import (
    Claim,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    GroundingTag,
)
from src.core.claim_graph import ClaimGraph
from src.core.claim_extractor import extract_claim_operation, build_claim_from_operation
from src.core.claim_validator import ClaimValidator
from src.core.epistemic_tagger import EpistemicTagger


@pytest.fixture
def pipeline():
    """完整的处理管线。"""
    return {
        "graph": ClaimGraph(),
        "validator": ClaimValidator(),
        "tagger": EpistemicTagger(),
    }


def process_speech(pipeline, output: SpeechOutput, agent_id: str, round_num: int):
    """模拟 orchestrator._process_speech 的 Claim Graph 部分。"""
    graph = pipeline["graph"]
    validator = pipeline["validator"]
    tagger = pipeline["tagger"]

    # 提取
    op = extract_claim_operation(output, agent_id, round_num)
    claim = build_claim_from_operation(op, agent_id, round_num)

    # 校验
    validation = validator.validate(op, graph)
    if validation.has_warnings:
        validator.apply_to_claim(claim, validation)

    # 标记
    tagger.tag(claim, graph)

    # 写入
    graph.add_claim(claim)

    # 处理 new_claims
    for detail in op.new_claims:
        graph.add_from_new_claim_detail(
            detail=detail,
            author=agent_id,
            round_num=round_num,
        )

    return claim


class TestFullLifecycle:
    """完整生命周期测试。"""

    def test_thesis_then_rebuttal_then_concession(self, pipeline):
        """提出 → 反驳 → 让步 的完整流程。"""
        # Round 1: Hayek 提出 Thesis
        output1 = SpeechOutput(
            speech="错配理论在机制层面有证据支撑。多巴胺系统与现代环境不匹配。",
            speech_type="Thesis",
            operation="thesis",
            stance_update="错配理论有解释力",
        )
        claim1 = process_speech(pipeline, output1, "hayek", 1)
        assert claim1.type == ClaimType.THESIS
        assert claim1.status == ClaimStatus.ACTIVE or claim1.status == ClaimStatus.UNCHALLENGED

        # Round 2: Marx 反驳
        output2 = SpeechOutput(
            speech="事后追认使理论丧失区分能力。当一个理论把任何不适都命名为错配时，它就丧失了区分能力。",
            speech_type="Dissent",
            operation="rebuttal",
            responds_to=claim1.id,
            target_claim="hayek: 错配理论有解释力",
        )
        claim2 = process_speech(pipeline, output2, "marx", 2)
        assert claim2.type == ClaimType.REBUTTAL
        assert claim2.responds_to == claim1.id

        # 检查原 Claim 状态变化
        updated_claim1 = pipeline["graph"].get_by_id(claim1.id)
        assert updated_claim1.status == ClaimStatus.CHALLENGED
        assert updated_claim1.challenge_count == 1

        # Round 3: Hayek 让步
        output3 = SpeechOutput(
            speech="我承认事后追认是一个有效的批评。我需要修正我的立场。",
            speech_type="Concede",
            operation="concession",
            responds_to=claim2.id,
            stance_update="修正：错配理论需要更精确的边界",
        )
        claim3 = process_speech(pipeline, output3, "hayek", 3)
        assert claim3.type == ClaimType.CONCESSION

    def test_thesis_with_new_claims(self, pipeline):
        """提出 Thesis 并附带多个 new_claims。"""
        output = SpeechOutput(
            speech="我认为环境错配是现代焦虑的根源。",
            speech_type="Thesis",
            operation="thesis",
            new_claims=[
                {
                    "content": "多巴胺系统与现代环境不匹配",
                    "epistemic_layer": "observation",
                    "evidence": ["神经科学数据"],
                },
                {
                    "content": "应引入社区信任网络",
                    "epistemic_layer": "exploitation",
                    "depends_on": ["claim_001"],
                },
            ],
        )
        process_speech(pipeline, output, "hayek", 1)

        # 检查图谱中有 3 个 Claim（1 个主 Claim + 2 个 new_claims）
        all_claims = pipeline["graph"].get_all()
        assert len(all_claims) == 3

    def test_ignore_operation(self, pipeline):
        """ignore 操作。"""
        # 先添加一个 Claim
        output1 = SpeechOutput(
            speech="论点A",
            speech_type="Thesis",
            operation="thesis",
        )
        claim1 = process_speech(pipeline, output1, "hayek", 1)

        # ignore 它
        output2 = SpeechOutput(
            speech="这个论点与当前讨论无关。",
            speech_type="Dissent",
            operation="ignore",
            responds_to=claim1.id,
            ignore_reason="irrelevant",
        )
        claim2 = process_speech(pipeline, output2, "marx", 2)
        assert claim2.type == ClaimType.IGNORE


class TestConsensusPromotion:
    """共识晋升测试。"""

    def test_uncontested_claim_becomes_consensus(self, pipeline):
        """无人挑战的 Claim 在存活 4 轮后晋升为共识。"""
        output = SpeechOutput(
            speech="错配理论有机制层证据。",
            speech_type="Thesis",
            operation="thesis",
        )
        claim = process_speech(pipeline, output, "hayek", 1)

        # 推进 5 轮
        for _ in range(5):
            pipeline["graph"].advance_all_survival()

        assert pipeline["graph"].get_by_id(claim.id).status == ClaimStatus.CONSENSUS
        assert len(pipeline["graph"].get_consensus()) == 1


class TestTopologySummary:
    """拓扑摘要测试。"""

    def test_summary_after_multiple_claims(self, pipeline):
        """多个 Claim 后的拓扑摘要。"""
        # 添加几个 Claim
        for i, (agent, speech_type, content) in enumerate([
            ("hayek", "Thesis", "错配理论有证据"),
            ("marx", "Dissent", "事后追认有问题"),
            ("hayek", "Extend", "需要更精确的边界"),
        ], 1):
            output = SpeechOutput(
                speech=content,
                speech_type=speech_type,
                operation={"Thesis": "thesis", "Dissent": "rebuttal", "Extend": "extension"}[speech_type],
            )
            process_speech(pipeline, output, agent, i)

        summary = pipeline["graph"].build_topology_summary()
        assert "claim_001" in summary
        assert "错配理论" in summary


class TestPhaseConsistency:
    """Phase1→Phase2 一致性校验集成测试。"""

    def test_consistency_map(self):
        """验证一致性映射表。"""
        from src.agents.base import BaseAgent
        # Thesis 只允许 thesis
        assert BaseAgent._PHASE_CONSISTENCY_MAP["Thesis"] == ["thesis"]
        # Dissent 只允许 rebuttal
        assert BaseAgent._PHASE_CONSISTENCY_MAP["Dissent"] == ["rebuttal"]
        # Extend 允许 extension 或 thesis
        assert "extension" in BaseAgent._PHASE_CONSISTENCY_MAP["Extend"]
        # Pass 不允许任何 operation
        assert BaseAgent._PHASE_CONSISTENCY_MAP["Pass"] == []
