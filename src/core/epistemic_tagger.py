"""认识论标记引擎（Epistemic Tagger）——非阻断性标签系统。

职责：
- 检查 Claim 的 epistemic_layer 依赖关系
- 对缺乏底层依赖的 Claim 打 [Unverified] / [Lacking Grounding] 标签
- 标签只做标注，不阻断 Claim 进入图谱

核心原则：
- 不 raise exception
- 不 reject / 不 retry
- 让博弈淘汰无根之木，不让代码阻断推演流程
"""
from __future__ import annotations

import logging
from typing import Optional

from src.core.claim_types import (
    Claim,
    EpistemicLayer,
    GroundingTag,
)
from src.core.claim_graph import ClaimGraph

logger = logging.getLogger(__name__)

# 认识论层级的依赖关系：
#   justification 依赖 exploitation 或 explanation
#   exploitation  依赖 explanation
#   explanation   依赖 observation
#   observation   无依赖
_LAYER_DEPENDENCIES: dict[EpistemicLayer, list[EpistemicLayer]] = {
    EpistemicLayer.OBSERVATION: [],
    EpistemicLayer.EXPLANATION: [EpistemicLayer.OBSERVATION],
    EpistemicLayer.EXPLOITATION: [EpistemicLayer.EXPLANATION],
    EpistemicLayer.JUSTIFICATION: [EpistemicLayer.EXPLANATION, EpistemicLayer.EXPLOITATION],
}


class EpistemicTagger:
    """认识论标记引擎——检查 Claim 的 epistemic_layer 依赖并打标签。"""

    def tag(
        self,
        claim: Claim,
        claim_graph: ClaimGraph,
        depends_on_claims: Optional[list[Claim]] = None,
    ) -> Optional[GroundingTag]:
        """对一个 Claim 进行认识论标记。

        Args:
            claim: 待标记的 Claim
            claim_graph: 当前图谱（用于查找依赖 Claim）
            depends_on_claims: 依赖的 Claim 列表（可选，如果不提供则从图谱中查找）

        Returns:
            设置的 GroundingTag，或 None（如果无需标记）
        """
        # observation 层不需要依赖，直接通过
        if claim.epistemic_layer == EpistemicLayer.OBSERVATION:
            claim.grounding = GroundingTag.VERIFIED
            return GroundingTag.VERIFIED

        # 获取依赖的 Claim
        if depends_on_claims is None:
            depends_on_claims = [
                claim_graph.get_by_id(dep_id)
                for dep_id in claim.depends_on
                if claim_graph.get_by_id(dep_id) is not None
            ]

        # 获取该层级需要的依赖类型
        required_layers = _LAYER_DEPENDENCIES.get(claim.epistemic_layer, [])

        # 检查依赖是否满足
        if not required_layers:
            claim.grounding = GroundingTag.VERIFIED
            return GroundingTag.VERIFIED

        # 检查 depends_on 中是否有满足要求的层级
        satisfied = False
        if depends_on_claims:
            dep_layers = {c.epistemic_layer for c in depends_on_claims}
            satisfied = any(rl in dep_layers for rl in required_layers)

        # 如果 depends_on 为空，检查图谱中是否存在同作者的底层 Claim
        if not satisfied and not claim.depends_on:
            author_claims = claim_graph.get_by_author(claim.author)
            dep_layers = {c.epistemic_layer for c in author_claims if c.id != claim.id}
            satisfied = any(rl in dep_layers for rl in required_layers)

        if not satisfied:
            # 缺乏底层依赖 → 打标签（非阻断）
            if claim.epistemic_layer == EpistemicLayer.JUSTIFICATION:
                tag = GroundingTag.LACKING_GROUNDING
            else:
                tag = GroundingTag.UNVERIFIED
            claim.grounding = tag
            logger.info(
                "Claim %s tagged %s: epistemic_layer=%s 缺乏 %s 层依赖",
                claim.id, tag.value, claim.epistemic_layer.value,
                [rl.value for rl in required_layers],
            )
            return tag

        claim.grounding = GroundingTag.VERIFIED
        return GroundingTag.VERIFIED
