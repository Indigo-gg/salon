"""Claim Validator——语义一致性校验器。

职责：
- 校验 responds_to 目标是否存在
- 校验 responds_to 语义相关性（embedding 相似度）
- 校验 operation 一致性（rebuttal 时内容是否包含否定信号）
- 校验失败打 [Needs Review] 标签，不阻断

核心原则：确定性代码做校验，不用 LLM 判断 LLM。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from src.core.claim_types import (
    Claim,
    ClaimOperation,
    ClaimType,
    GroundingTag,
)

logger = logging.getLogger(__name__)


# 否定/质疑语义的关键词（中英文）
_NEGATION_PATTERNS_ZH = re.compile(
    r"(不|并非|并非如此|恰恰相反|反驳|质疑|否定|推翻|矛盾|站不住|有漏洞|"
    r"错误|谬误|忽视|忽略了|问题在于|致命|致命缺陷|无法成立|难以成立|"
    r"实际上|事实上|然而|但是|但|可是|不过|却|反而|相反|恰恰|反倒是)"
)

_NEGATION_PATTERNS_EN = re.compile(
    r"\b(however|but|contrary|refute|dispute|negate|reject|invalidate|"
    r"flaw|fallacy|problem|issue|incorrect|wrong|overlooks|ignores|"
    r"actually|in fact|on the contrary|nevertheless|nonetheless)\b",
    re.IGNORECASE,
)


@dataclass
class ValidationResult:
    """校验结果。"""
    is_valid: bool = True
    tags: list[str] = field(default_factory=list)  # 需要打的标签
    warnings: list[str] = field(default_factory=list)  # 警告信息

    def add_warning(self, msg: str) -> None:
        self.warnings.append(msg)
        self.tags.append(GroundingTag.NEEDS_REVIEW.value)

    @property
    def has_warnings(self) -> bool:
        return len(self.warnings) > 0


class ClaimValidator:
    """语义一致性校验器——在 Claim 进入图谱前做确定性校验。"""

    def __init__(
        self,
        embedding_fn=None,
        similarity_threshold: float = 0.3,
    ) -> None:
        """
        Args:
            embedding_fn: 文本转向量的函数（可选）。签名为 (str) -> list[float]。
                          如果不提供，跳过 embedding 相似度检查。
            similarity_threshold: responds_to 语义相关性的最低阈值。
        """
        self._embedding_fn = embedding_fn
        self._similarity_threshold = similarity_threshold

    def validate(
        self,
        op: ClaimOperation,
        claim_graph=None,  # ClaimGraph，避免循环导入用 duck typing
    ) -> ValidationResult:
        """校验一次 Claim 操作。

        Args:
            op: 待校验的 Claim 操作
            claim_graph: 当前的 ClaimGraph（用于检查 responds_to 目标是否存在）

        Returns:
            ValidationResult（tags 中可能包含 needs_review）
        """
        result = ValidationResult()

        # 1. responds_to 目标存在性检查
        if op.target_claim_id and claim_graph is not None:
            target = claim_graph.get_by_id(op.target_claim_id)
            if target is None:
                result.add_warning(
                    f"responds_to 目标 '{op.target_claim_id}' 不存在于图谱中"
                )

            # 2. responds_to 语义相关性（embedding 相似度）
            elif self._embedding_fn is not None:
                similarity = self._compute_similarity(op.core_argument, target.content)
                if similarity < self._similarity_threshold:
                    result.add_warning(
                        f"发言内容与目标 Claim '{op.target_claim_id}' "
                        f"语义相似度过低 ({similarity:.2f} < {self._similarity_threshold})"
                    )

        # 3. operation 一致性检查
        if op.operation == ClaimType.REBUTTAL:
            if not self._contains_negation_signal(op.core_argument):
                result.add_warning(
                    f"声明 operation='rebuttal' 但核心论点未检测到否定/质疑信号"
                )

        # 4. concession 必须有目标
        if op.operation == ClaimType.CONCESSION and not op.target_claim_id:
            result.add_warning(
                "concession 操作必须指定 responds_to 目标"
            )

        # 5. ignore 必须有理由
        if op.operation == ClaimType.IGNORE and not op.ignore_reason:
            result.add_warning(
                "ignore 操作必须声明 ignore_reason"
            )

        return result

    def apply_to_claim(self, claim: Claim, result: ValidationResult) -> None:
        """将校验结果应用到 Claim 上（打标签）。"""
        if result.tags:
            if claim.grounding is None or claim.grounding == GroundingTag.VERIFIED:
                claim.grounding = GroundingTag.NEEDS_REVIEW
            logger.info("Claim %s tagged: %s", claim.id, result.tags)

    def validate_and_retry(
        self,
        speech_output,
        claim_graph=None,
        retry_fn=None,
        agent_name: str = "unknown",
        max_retries: int = 1,
    ):
        """校验 SpeechOutput 的 Claim 操作，必要时重试一次。

        Args:
            speech_output: Agent 的 SpeechOutput
            claim_graph: 当前的 ClaimGraph
            retry_fn: 重试函数，签名为 (correction_hint: str) -> SpeechOutput
            agent_name: Agent 名称（用于日志）
            max_retries: 最大重试次数（默认 1）

        Returns:
            校验后的 SpeechOutput（可能是重试后的）
        """
        from src.core.claim_extractor import extract_claim_operation

        op = extract_claim_operation(speech_output, agent_name, 0)
        result = self.validate(op, claim_graph)

        if not result.has_warnings:
            return speech_output

        # 记录警告
        for w in result.warnings:
            logger.info("[%s] ClaimValidator warning: %s", agent_name, w)

        # 重试（最多 max_retries 次）
        if retry_fn and max_retries > 0:
            hint = self._build_correction_hint(result)
            try:
                new_output = retry_fn(hint)
                # 对重试结果再次校验
                new_op = extract_claim_operation(new_output, agent_name, 0)
                new_result = self.validate(new_op, claim_graph)
                if not new_result.has_warnings:
                    logger.info("[%s] ClaimValidator: retry succeeded", agent_name)
                    return new_output
                else:
                    logger.info("[%s] ClaimValidator: retry still has warnings, accepting", agent_name)
                    return new_output
            except Exception as e:
                logger.warning("[%s] ClaimValidator retry failed: %s", agent_name, e)

        return speech_output

    @staticmethod
    def _build_correction_hint(result: ValidationResult) -> str:
        """从校验结果构建修正提示。"""
        hints = []
        for w in result.warnings:
            if "不存在" in w:
                hints.append("你引用的 Claim ID 不存在，请检查图谱中的正确 ID。")
            elif "否定" in w or "质疑" in w:
                hints.append("你声明要反驳，但内容中没有检测到否定或质疑信号。请明确表达你的反驳论点。")
            elif "concession" in w.lower():
                hints.append("concede 操作必须指定你要让步的目标 Claim。")
            elif "ignore" in w.lower():
                hints.append("ignore 操作必须说明理由。")
            else:
                hints.append(w)
        return "校验提示：" + " ".join(hints)

    def _compute_similarity(self, text_a: str, text_b: str) -> float:
        """计算两段文本的余弦相似度。"""
        if self._embedding_fn is None:
            return 1.0  # 无 embedding 函数时默认通过
        try:
            vec_a = self._embedding_fn(text_a)
            vec_b = self._embedding_fn(text_b)
            return _cosine_similarity(vec_a, vec_b)
        except Exception as e:
            logger.warning("Embedding 计算失败: %s", e)
            return 1.0  # 计算失败时默认通过，不阻断

    @staticmethod
    def _contains_negation_signal(text: str) -> bool:
        """检查文本是否包含否定/质疑语义信号。"""
        return bool(_NEGATION_PATTERNS_ZH.search(text) or _NEGATION_PATTERNS_EN.search(text))


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """计算两个向量的余弦相似度。纯 Python 实现，不依赖 numpy。"""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)
