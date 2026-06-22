"""Claim Extractor——从 Agent 的 SpeechOutput 中提取结构化 Claim。

职责：
- 将 SpeechOutput 的自由文本字段转化为 ClaimOperation
- 映射 speech_type → ClaimType
- 从 target_claim / mentions 推断 responds_to
- 提取核心论点摘要

注意：这是纯数据转换，不调用 LLM。
"""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Optional

from src.core.claim_types import (
    Claim,
    ClaimOperation,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    NewClaimDetail,
)

if TYPE_CHECKING:
    from src.agents.base import SpeechOutput

logger = logging.getLogger(__name__)


# speech_type → ClaimType 映射表
_SPEECH_TYPE_MAP: dict[str, ClaimType] = {
    "Thesis": ClaimType.THESIS,
    "Dissent": ClaimType.REBUTTAL,
    "Extend": ClaimType.EXTENSION,
    "Concede": ClaimType.CONCESSION,
    "New_Angle": ClaimType.THESIS,  # 新角度视同新主张
    "Ask": ClaimType.THESIS,        # 提问视同引入新视角
    "Pass": ClaimType.THESIS,       # Pass 不应产生 Claim，但做兜底
}


def _extract_core_argument(speech: str, max_len: int = 100) -> str:
    """从发言文本中提取核心论点的一句话摘要。

    策略：取第一句或前 max_len 个字符，去掉礼貌性前缀。
    """
    if not speech:
        return "（未提供论点）"

    # 去掉常见的礼貌性开头
    cleaned = re.sub(
        r"^(说得很好|说得好|有道理|有启发|我同意|非常认同|确实如此|你提出了一个.*?区分)[，,。.！!]?\s*",
        "",
        speech.strip(),
    )

    if not cleaned:
        cleaned = speech.strip()

    # 取第一句（以句号、问号、叹号、换行分割）
    first_sentence = re.split(r"[。？！\n]", cleaned)[0].strip()

    if len(first_sentence) > max_len:
        first_sentence = first_sentence[:max_len] + "…"

    return first_sentence or "（未提供论点）"


def _find_responds_to_claim_id(
    speech_output: SpeechOutput,
    agent_name_map: dict[str, str] | None = None,
) -> Optional[str]:
    """从 SpeechOutput 获取 responds_to 的 Claim ID。"""
    # 直接从 SpeechOutput 的 responds_to 字段获取（阶段一新增）
    if speech_output.responds_to:
        return speech_output.responds_to
    return None


def extract_claim_operation(
    speech_output: SpeechOutput,
    agent_id: str,
    round_num: int,
    agent_name_map: dict[str, str] | None = None,
) -> ClaimOperation:
    """从 SpeechOutput 提取一次 Claim 操作。

    Args:
        speech_output: Agent 的结构化输出
        agent_id: Agent 的唯一标识
        round_num: 当前轮次
        agent_name_map: agent_name → agent_id 的映射（可选，用于从 mentions 推断）

    Returns:
        ClaimOperation 对象
    """
    # 映射 speech_type → operation（如果 SpeechOutput 直接提供了 operation，优先使用）
    if speech_output.operation:
        _OP_MAP = {
            "thesis": ClaimType.THESIS,
            "rebuttal": ClaimType.REBUTTAL,
            "extension": ClaimType.EXTENSION,
            "concession": ClaimType.CONCESSION,
            "ignore": ClaimType.IGNORE,
        }
        operation = _OP_MAP.get(speech_output.operation, ClaimType.THESIS)
    else:
        operation = _SPEECH_TYPE_MAP.get(speech_output.speech_type, ClaimType.THESIS)

    # 获取 responds_to
    responds_to = _find_responds_to_claim_id(speech_output, agent_name_map)

    # 提取核心论点
    core_argument = _extract_core_argument(speech_output.speech)

    # 提取证据（从 understood_claims 和 speech 中提取）
    evidence: list[str] = []
    if speech_output.stance_update and speech_output.stance_update != "（未明确表达）":
        evidence.append(speech_output.stance_update)

    # 提取 new_claims（从 SpeechOutput 的 new_claims 字段）
    new_claims: list[NewClaimDetail] = []
    if speech_output.new_claims:
        for nc in speech_output.new_claims:
            if isinstance(nc, dict):
                new_claims.append(NewClaimDetail(
                    content=nc.get("content", ""),
                    epistemic_layer=nc.get("epistemic_layer", "observation"),
                    evidence=nc.get("evidence", []),
                    depends_on=nc.get("depends_on", []),
                ))
            elif isinstance(nc, NewClaimDetail):
                new_claims.append(nc)

    # 提取 ignore_reason（当 operation 为 ignore 时）
    ignore_reason = None
    if speech_output.ignore_reason and operation == ClaimType.IGNORE:
        from src.core.claim_types import IgnoreReason
        _REASON_MAP = {
            "irrelevant": IgnoreReason.IRRELEVANT,
            "trivial": IgnoreReason.TRIVIAL,
            "already_addressed": IgnoreReason.ALREADY_ADDRESSED,
            "malformed": IgnoreReason.MALFORMED,
        }
        ignore_reason = _REASON_MAP.get(speech_output.ignore_reason)

    return ClaimOperation(
        target_claim_id=responds_to,
        operation=operation,
        core_argument=core_argument,
        evidence=evidence,
        new_claims=new_claims,
        ignore_reason=ignore_reason,
    )


def build_claim_from_operation(
    op: ClaimOperation,
    agent_id: str,
    round_num: int,
) -> Claim:
    """从 ClaimOperation 构建一个 Claim 对象（用于插入 ClaimGraph）。

    这是"对已有 Claim 的操作"对应的 Claim 节点。
    随附的 new_claims 需要单独调用 ClaimGraph.add_from_new_claim_detail()。
    """
    # THESIS 类型的 Claim 初始状态为 UNCHALLENGED（等待被挑战）
    # 其他类型（rebuttal/extension/concession/ignore）初始状态为 ACTIVE
    if op.operation == ClaimType.THESIS and not op.target_claim_id:
        initial_status = ClaimStatus.UNCHALLENGED
    else:
        initial_status = ClaimStatus.ACTIVE

    return Claim(
        id="",  # 由 ClaimGraph.add_claim() 自动生成
        author=agent_id,
        round_introduced=round_num,
        content=op.core_argument,
        evidence=op.evidence,
        epistemic_layer=EpistemicLayer.OBSERVATION,  # 默认值，后续由 EpistemicTagger 修正
        type=op.operation,
        responds_to=op.target_claim_id,
        status=initial_status,
    )
