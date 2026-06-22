"""
Claim 数据模型——GMARA 架构的核心数据结构。

定义论点图谱（Claim Graph）中所有节点、边、操作的类型。
纯数据结构，不涉及 LLM 调用。
"""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# ============================================================
#  枚举类型
# ============================================================

class ClaimType(str, Enum):
    """论点操作类型——Agent 对 Claim 可以执行的动作。"""
    THESIS = "thesis"              # 提出新主张
    REBUTTAL = "rebuttal"          # 反驳已有主张
    EXTENSION = "extension"        # 在已有主张基础上延伸
    CONCESSION = "concession"      # 承认对方有理，放弃自己的主张
    IGNORE = "ignore"              # 显式拒绝回应（需说明理由）
    QUESTION = "question"          # 问题节点（图谱驱动的核心节点）


class ClaimStatus(str, Enum):
    """论点在图谱中的生命周期状态。"""
    ACTIVE = "active"              # 正在被讨论
    UNCHALLENGED = "unchallenged"  # 提出后无人挑战
    CHALLENGED = "challenged"      # 被反驳但原作者尚未回应
    ABANDONED = "abandoned"        # 原作者多轮未回应，视为放弃
    CONCEDED = "conceded"          # 原作者主动让步
    IGNORED = "ignored"            # 被多人显式忽略，从活跃图谱剪枝
    CONSENSUS = "consensus"        # 长期无人挑战且存活 N 轮，提升为共识


class QuestionStatus(str, Enum):
    """问题节点的生命周期状态。"""
    UNEXPLORED = "unexplored"      # 尚未开始讨论
    ACTIVE = "active"              # 正在讨论中
    WELL_COVERED = "well_covered"  # 已有足够深度（多个 Claim + 高覆盖度）
    PARKED = "parked"              # 暂时搁置（战略判断或用户指令）


class EpistemicLayer(str, Enum):
    """认识论层级——Claim 的知识类型。"""
    OBSERVATION = "observation"        # 可验证的客观现象
    EXPLANATION = "explanation"        # 揭示机制或因果
    EXPLOITATION = "exploitation"      # 基于机制的操作化方法
    JUSTIFICATION = "justification"    # 理论支撑


class GroundingTag(str, Enum):
    """认识论标记——非阻断性标签，由 EpistemicTagger 自动打标。"""
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    LACKING_GROUNDING = "lacking_grounding"
    NEEDS_REVIEW = "needs_review"


class IgnoreReason(str, Enum):
    """Agent 选择 ignore 时必须声明的理由。"""
    IRRELEVANT = "irrelevant"          # 与当前讨论无关
    TRIVIAL = "trivial"                # 太琐碎，不值得回应
    ALREADY_ADDRESSED = "already_addressed"  # 已经在之前的发言中回应过
    MALFORMED = "malformed"            # Claim 本身逻辑不通


# ============================================================
#  核心数据模型
# ============================================================

class Claim(BaseModel):
    """
    论点图谱中的一个节点。

    每个 Claim 代表一个原子化的核心主张，包含其内容、来源、
    认识论属性、生命周期状态以及与其他 Claim 的逻辑关系。
    """

    # --- 身份标识 ---
    id: str = Field(description="Claim 的唯一标识符，格式如 'claim_001'")
    author: str = Field(description="提出该 Claim 的 Agent ID")
    round_introduced: int = Field(description="该 Claim 首次出现的轮次")

    # --- 内容 ---
    content: str = Field(description="核心主张的一句话摘要")
    evidence: list[str] = Field(default_factory=list, description="支撑该主张的具体证据")

    # --- 问题关联 ---
    question_id: str = Field(
        default="",
        description="关联的问题节点 ID（type=QUESTION 的 Claim）。所有非 QUESTION 类型的 Claim 都应关联到一个问题。",
    )

    # --- 认识论属性 ---
    epistemic_layer: EpistemicLayer = Field(
        default=EpistemicLayer.OBSERVATION,
        description="该 Claim 的认识论层级",
    )
    grounding: Optional[GroundingTag] = Field(
        default=None,
        description="认识论标记（由 EpistemicTagger 自动设置）。None 表示尚未标记。",
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description="认识论依赖的 Claim ID 列表（建议性，非强制）",
    )

    # --- 逻辑关系 ---
    type: ClaimType = Field(default=ClaimType.THESIS, description="该 Claim 的操作类型")
    responds_to: Optional[str] = Field(
        default=None,
        description="该 Claim 回应的目标 Claim ID。THESIS 类型可为空。",
    )
    challenged_by: list[str] = Field(
        default_factory=list,
        description="挑战该 Claim 的 Claim ID 列表",
    )

    # --- 统计计数 ---
    support_count: int = Field(default=0, description="被多少 Claim 支持")
    challenge_count: int = Field(default=0, description="被挑战次数")
    ignore_count: int = Field(default=0, description="被显式忽略的次数")

    # --- 生命周期 ---
    status: ClaimStatus = Field(default=ClaimStatus.ACTIVE, description="当前状态")
    question_status: Optional[QuestionStatus] = Field(
        default=None,
        description="问题节点的生命周期状态（仅 type=QUESTION 时有效）",
    )
    last_response_round: Optional[int] = Field(
        default=None,
        description="最后一次被回应的轮次。None 表示从未被回应。",
    )
    survived_rounds: int = Field(default=0, description="存活轮数（从提出到现在）")

    def mark_challenged(self, challenger_id: str) -> None:
        """被另一个 Claim 挑战时更新状态。"""
        if challenger_id not in self.challenged_by:
            self.challenged_by.append(challenger_id)
        self.challenge_count = len(self.challenged_by)
        if self.status in (ClaimStatus.UNCHALLENGED, ClaimStatus.ACTIVE):
            self.status = ClaimStatus.CHALLENGED

    def mark_ignored(self) -> None:
        """被显式忽略时更新计数。"""
        self.ignore_count += 1

    def mark_responded(self, round_num: int) -> None:
        """被回应时更新最后回应轮次。"""
        self.last_response_round = round_num

    def advance_survival(self) -> None:
        """每轮推进时调用，增加存活轮数。"""
        self.survived_rounds += 1


class NewClaimDetail(BaseModel):
    """
    Agent 在发言中提出的新主张——嵌套在 SpeechOutput 的 new_claims 字段中。

    与 Claim 的区别：这是 Agent 声明的信息，尚未经过 ClaimValidator 校验
    和 EpistemicTagger 标记。进入 ClaimGraph 后会被转化为完整的 Claim。
    """

    content: str = Field(description="核心主张的一句话摘要")
    epistemic_layer: EpistemicLayer = Field(
        default=EpistemicLayer.OBSERVATION,
        description="Agent 自声明的认识论层级",
    )
    evidence: list[str] = Field(default_factory=list, description="具体证据")
    depends_on: list[str] = Field(
        default_factory=list,
        description="认识论依赖的 Claim ID 列表",
    )


class ClaimOperation(BaseModel):
    """
    Agent 对 Claim Graph 的一次操作——从 SpeechOutput 中提取。

    包含对已有 Claim 的操作（rebuttal/extension/concession/ignore）
    和可能附带的新 Claim 列表。
    """

    target_claim_id: Optional[str] = Field(
        default=None,
        description="操作目标 Claim 的 ID。THESIS 类型（纯新主张）可为空。",
    )
    operation: ClaimType = Field(description="操作类型")
    core_argument: str = Field(description="核心论点的一句话摘要")
    evidence: list[str] = Field(default_factory=list, description="支撑论据")
    new_claims: list[NewClaimDetail] = Field(
        default_factory=list,
        description="随本次发言一并提出的新主张",
    )
    ignore_reason: Optional[IgnoreReason] = Field(
        default=None,
        description="当 operation 为 ignore 时，必须声明的理由",
    )
