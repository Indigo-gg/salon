"""议题战略家——管理讨论的维度空间，守护初始主题不被偏离。

战略家的核心职责：
1. 开局生成 DiscussionRoadmap（从主题提取不可放弃的维度）
2. 每轮对照路线图检查进度，决定是否切换维度
3. 生成锚定问题 + CoT 模板，注入发言者的思考过程
4. 生成主持人场控通知（主持人只做传递，不做内容判断）
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from src.agents.base import BaseAgent, DiscussionContext
from src.config import SalonConfig
from src.llm.prompts import build_strategist_prompt
from src.models import AnchorCoverageCheck

if TYPE_CHECKING:
    from src.core.agenda_graph import AgendaGraph
    from src.llm.client import LLMClient

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 路线图模型（开局一次性生成，整个会话期间不变）
# ---------------------------------------------------------------------------

class MandatoryDim(BaseModel):
    """必须覆盖的讨论维度"""
    id: str = Field(description="维度的简短标识，如 dim_a")
    label: str = Field(description="维度的一句话描述")
    core_question: str = Field(
        description="这个维度要回答的核心问题——具体、有争议、所有视角都能切入"
    )
    why_mandatory: str = Field(description="为什么这个维度不能跳过（与初始主题的关联）")
    escape_valves: list[str] = Field(
        default_factory=list,
        description="允许角色从哪些角度切入这个维度（给角色留灵活性）"
    )


class DiscussionRoadmap(BaseModel):
    """讨论路线图——开局一次性生成，锁定讨论必须覆盖的维度。"""
    topic: str = Field(description="讨论话题")
    core_question: str = Field(description="从主题中提取的核心追问（一句话）")
    mandatory_dimensions: list[MandatoryDim] = Field(
        description="3-4 个必须覆盖的维度"
    )
    dimension_sequence: list[str] = Field(
        description="建议的维度探索顺序（维度 ID 列表）"
    )


# ---------------------------------------------------------------------------
# 每轮输出模型
# ---------------------------------------------------------------------------


class StrategyOutput(BaseModel):
    """战略家每轮输出——仅内容生成，不做状态决策。

    维度切换（should_switch）和当前维度（current_dimension_id）由代码状态机决定，
    战略家只需为当前维度生成引导性内容。
    """

    # 锚定问题（纯内容生成）
    anchor_question: str = Field(
        description="本轮锚定问题——具体、有争议、与当前维度直接对齐"
    )

    # 当前问题（与 V2 对齐，作为参与者的发言约束）
    current_question: str = Field(
        default="",
        description="当前要讨论的具体问题。必须是可回答的、有争议空间的。"
    )

    # CoT 模板（已废弃，保留兼容）
    cot_template: str = Field(
        default="",
        description="[已废弃] 保留向后兼容。参与者自主决定思考方式。"
    )

    # 主持人通知（纯内容生成）
    moderator_notice: str | None = Field(
        default=None,
        description="战略家决定的场控通知（主持人只做传递）"
    )

    # 建议性字段（代码可覆盖）
    grounding_needed: bool = Field(
        default=False,
        description="留 False，由系统根据客观数据自动判断。"
    )
    preferred_agents: list[str] = Field(
        default_factory=list,
        description="建议优先发言的参与者 agent ID（提升排序优先级，不限制其他人发言）。可以留空。"
    )

    # 评估字段（供代码交叉验证，不直接驱动状态转移）
    anchor_coverage: AnchorCoverageCheck | None = Field(
        default=None,
        description="上一轮锚定问题的回应评估（供代码交叉验证）"
    )


# ---------------------------------------------------------------------------
# V2 输出模型（议程图驱动）
# ---------------------------------------------------------------------------


class AgendaUpdate(BaseModel):
    """议程图更新操作。"""
    action: str = Field(
        description="操作类型",
        json_schema_extra={"enum": ["add", "merge", "park", "unpark"]},
    )
    node_id: str = Field(description="目标节点 ID")
    question: str | None = Field(default=None, description="新问题文本（add 时必填）")
    merge_into: str | None = Field(default=None, description="合并目标节点 ID（merge 时必填）")
    reason: str = Field(default="", description="操作原因")


class StrategyOutputV2(BaseModel):
    """战略家 V2 输出——议程图驱动，替代 cot_template。

    与 V1 的区别：
    - current_question 替代 anchor_question（更具体，参与者只需回应这个问题）
    - discussion_intent 指导讨论的大方向
    - thinking_hints 替代 cot_template（条件性注入，非强制）
    - agenda_updates 操作议程图（受 SessionController 审批）
    - 移除 cot_template（参与者自主决定思考方式）
    """

    current_question: str = Field(
        description="当前要讨论的具体问题。必须是可回答的、有争议空间的。"
    )

    discussion_intent: str = Field(
        description="这个问题的讨论目的",
        json_schema_extra={"enum": [
            "explore",      # 探索：还没有明确方向，需要多方发散
            "contend",      # 交锋：需要正反两方的碰撞
            "deepen",       # 深化：已有初步共识，需要追问深层原因
            "establish",    # 立论：需要参与者建立明确的立场和论证
            "synthesize",   # 综合：需要整合多方观点
        ]},
    )

    thinking_hints: list[str] | None = Field(
        default=None,
        description="仅在检测到具体问题时填写。格式为中立的系统观察（如'本角色最近三轮论证模式单一'），"
        "不是内心独白。留 null 表示不需要提示。"
    )

    agenda_updates: list[AgendaUpdate] = Field(
        default_factory=list,
        description="对议程图的更新操作。add=添加新问题节点，park=搁置，merge=合并，unpark=取消搁置。"
    )

    moderator_notice: str | None = Field(
        default=None,
        description="战略家决定的场控通知（主持人只做传递）"
    )

    grounding_needed: bool = Field(
        default=False,
        description="建议：当前讨论是否需要用具体场景来推进"
    )

    preferred_agents: list[str] = Field(
        default_factory=list,
        description="建议优先发言的参与者 agent ID（提升排序优先级，不限制其他人发言）。可以留空。"
    )

    anchor_coverage: AnchorCoverageCheck | None = Field(
        default=None,
        description="上一轮问题的回应评估（供代码交叉验证）"
    )

    topic_relevance: float = Field(
        ge=0.0, le=1.0, default=0.5,
        description="当前讨论与原始话题的关联度。0=完全无关，0.5=讨论衍生问题，1=直接讨论原始话题"
    )


# ---------------------------------------------------------------------------
# 向后兼容的旧模型（逐步废弃）
# ---------------------------------------------------------------------------

class NewDimension(BaseModel):
    """战略家建议新增的维度（旧模型，保留兼容）"""
    id: str = Field(description="维度的简短标识")
    label: str = Field(description="维度的一句话描述")
    rationale: str = Field(description="为什么这个维度值得讨论")


class MapUpdate(BaseModel):
    """维度地图更新指令（旧模型，保留兼容）"""
    mark_covered: list[str] = Field(default_factory=list)
    mark_active: list[str] = Field(default_factory=list)
    add_dimension: list[NewDimension] = Field(default_factory=list)
    depth_increment: list[str] = Field(default_factory=list)
    archive_dimension: list[str] = Field(default_factory=list)


class DirectionGuidance(BaseModel):
    """本轮方向建议（旧模型，保留兼容）"""
    target_dimension: str = Field(description="下一步建议探索的维度 ID")
    reason: str = Field(description="为什么选这个维度")
    anchor_question: str = Field(description="锚定问题")
    preferred_agents: list[str] = Field(default_factory=list)


class DimensionMapInit(BaseModel):
    """维度地图初始化输出（旧模型，保留兼容）"""
    dimensions: list[InitDimension] = Field(description="初始化的维度列表")


class InitDimension(BaseModel):
    """初始化维度（旧模型，保留兼容）"""
    id: str
    label: str
    rationale: str
    depends_on: list[str] = Field(default_factory=list)
    type: str = Field(default="core", json_schema_extra={"enum": ["core", "placeholder"]})


# ---------------------------------------------------------------------------
# 战略家 Agent
# ---------------------------------------------------------------------------

class TopicStrategist(BaseAgent):
    """议题战略家——议程守护者，不是即兴配合者。"""

    def __init__(self, agent_id: str, soul_path: str, config: SalonConfig):
        super().__init__(agent_id, soul_path, config)
        self.role = "strategist"
        self._roadmap: DiscussionRoadmap | None = None
        self._last_anchor_question: str = ""
        self._last_dimension_id: str = ""
        # anchor_coverage 缓冲状态
        self._consecutive_poor_coverage: int = 0  # 连续低覆盖轮次
        self._consecutive_escalation: int = 0     # 连续升级次数

    @property
    def roadmap(self) -> DiscussionRoadmap | None:
        return self._roadmap

    # ------------------------------------------------------------------
    # 路线图初始化（开局一次性调用）
    # ------------------------------------------------------------------

    def initialize_roadmap(
        self,
        topic: str,
        llm: LLMClient,
        total_rounds: int,
        language: str = "zh",
    ) -> DiscussionRoadmap | None:
        """从主题中提取不可放弃的维度，生成讨论路线图。

        Args:
            topic: 讨论话题
            llm: LLM 客户端
            total_rounds: 总轮次（用于估算每维度轮次）
            language: 语言

        Returns:
            DiscussionRoadmap 或 None（解析失败时）
        """
        # 根据总轮次给出节奏建议
        if total_rounds <= 10:
            pacing_hint = "轮次紧张（≤10轮），建议只锁定 2-3 个最核心的维度，每个维度 2-3 轮。宁可少而深，不要浅而散。"
        elif total_rounds <= 20:
            pacing_hint = "轮次适中（10-20轮），建议 3-4 个维度，每个维度 3-5 轮。前半段探索，后半段收敛。"
        else:
            pacing_hint = "轮次充裕（>20轮），建议 3-4 个维度，每个维度可以深入 5-8 轮。有足够空间让不同视角充分碰撞。"

        # 第一步：分解话题为独立子问题（只考虑覆盖性，不考虑可讨论性）
        decompose_prompt = f"""给定讨论话题：{topic}

请将这个话题分解为 3-5 个独立的子问题。
要求：每个子问题必须是原题的一个不可省略的方面。
不要考虑"是否容易讨论"，只考虑"是否完整覆盖了原题"。

特别注意：如果话题包含两个或多个明显不同的方面（如"是什么"和"怎么办"），
每个方面都必须被独立列为子问题。

输出格式（纯文本列表）：
- 子问题 1: ...
- 子问题 2: ...
- ..."""

        decompose_messages = [
            {
                "role": "system",
                "content": f"你是议题分析专家。请将话题分解为完整的子问题集合。语言：{language}",
            },
            {"role": "user", "content": decompose_prompt},
        ]

        try:
            sub_questions_text = llm.chat(decompose_messages)
            logger.info(f"[Strategist] 子问题分解完成: {sub_questions_text[:200]}...")
        except Exception as e:
            logger.warning(f"[Strategist] 子问题分解失败，使用单步生成: {e}")
            sub_questions_text = ""

        # 第二步：从子问题生成路线图
        sub_q_section = ""
        if sub_questions_text:
            sub_q_section = f"""
=== 子问题分解（第一步产出，供参考）===
{sub_questions_text}

请基于以上子问题，设计 3-4 个讨论维度。每个维度应该覆盖一个或多个子问题。
确保所有子问题都被至少一个维度覆盖。"""

        action = f"""给定讨论话题：{topic}
总轮次：{total_rounds}
{sub_q_section}

请将这个话题拆解为 3-4 个**不可放弃**的讨论维度。

每个维度必须满足：
1. 它回答了这个话题中一个不可回避的核心子问题
2. 如果跳过它，讨论就是不完整的
3. 不同思想传统在这个维度上必然会有碰撞

请先分析该话题的【核心属性】，它属于以下哪一类（或哪几类的结合）：
1. 社会/伦理类（探讨资源分配、人类命运、道德边界）
2. 技术/科学类（探讨实现路径、技术优劣、原理突破）
3. 商业/战略类（探讨商业模式、市场竞争、经济效益）
4. 哲学/人文类（探讨意义、历史演变、美学价值）

根据判断出的【核心属性】，设计维度。

【深度要求】不管是什么属性的话题，维度设计必须包含"底层张力"：
- 如果是技术/商业类：必须包含"Trade-off（核心代价与权衡）"维度
  （例："追求性能必定牺牲安全？""规模化会不会杀死差异化？"）
- 如果是社会/人文类：必须包含"隐性假设的刺破"维度
  （例："这个问题是不是由于我们默认了某种不合理的前提导致的？"）
- 如果是混合类：维度之间应该有张力，不同属性的维度应该互相构成挑战

为每个维度定义 core_question：
- 这个问题必须是具体的、有争议的
- 所有思想传统/技术流派都能从自己的角度切入
- 不要问"你怎么看"——要问"凭什么"、"代价是什么"、"如果前提崩溃了呢"

维度数量：3-4 个（不要贪多，锁定最核心的）。

节奏提示：{pacing_hint}

请给出建议的探索顺序（dimension_sequence），但讨论中可以根据实际情况调整。"""

        messages = [
            {
                "role": "system",
                "content": (
                    "你是议题战略家。你的职责是为讨论话题设计路线图。\n"
                    "路线图将锁定讨论必须覆盖的维度，防止讨论被角色的灵魂滤镜带偏。\n"
                    f"语言：{language}"
                ),
            },
            {"role": "user", "content": action},
        ]
        try:
            result = llm.chat_structured(messages, DiscussionRoadmap)
            if result:
                self._roadmap = result
                logger.info(
                    f"[Strategist] 路线图已生成: {len(result.mandatory_dimensions)} 个维度, "
                    f"核心追问: {result.core_question}"
                )
            return result
        except Exception as e:
            logger.warning(f"[Strategist] 路线图生成失败: {e}")
            return None

    # ------------------------------------------------------------------
    # 每轮战略决策
    # ------------------------------------------------------------------

    def decide_strategy(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        round_analysis_text: str,
        round_num: int,
        total_rounds: int,
        last_anchor_question: str = "",
        last_anchor_coverage: AnchorCoverageCheck | None = None,
        language: str = "zh",
        previous_dimension_summary: str = "",
        should_elevate: bool = False,
        elevate_reason: str = "",
        recent_notices: list[str] | None = None,
        coverage_ratio: float = 0.0,
    ) -> StrategyOutput | None:
        """每轮战略决策——对照路线图检查进度，决定下一步。

        Args:
            context: 战略家的讨论上下文
            llm: LLM 客户端
            round_analysis_text: 记录员本轮分析的格式化文本
            round_num: 当前轮次
            total_rounds: 总轮次
            last_anchor_question: 上一轮的锚定问题
            last_anchor_coverage: 上一轮锚定问题的回应检查
            language: 语言

        Returns:
            StrategyOutput 或 None（解析失败时）
        """
        if not self._roadmap:
            logger.warning("[Strategist] 路线图未初始化，无法决策")
            return None

        rounds_left = total_rounds - round_num
        roadmap_text = self._format_roadmap()

        # 节奏阶段判断（结合轮次进度和实际维度覆盖率）
        progress = round_num / total_rounds
        if progress <= 0.3:
            phase_hint = (
                "当前处于讨论前段（≤30%）。可以花时间在当前维度上深入，"
                "让不同角色充分亮明立场。不要急于切换维度。"
            )
        elif progress <= 0.7:
            phase_hint = (
                "当前处于讨论中段（30%-70%）。这是核心探索期。"
                "如果当前维度已被多人从不同角度回应，应该切换到下一个维度。"
                "确保所有维度都有机会被讨论。"
            )
        else:
            phase_hint = (
                "当前处于讨论后段（>70%）。剩余轮次有限。"
                "如果还有未覆盖的维度，必须立即切换——即使当前维度讨论正酣。"
                "如果所有维度都已覆盖，可以进入收敛总结。"
            )

        # 覆盖率修正：让 phase_hint 感知实际维度覆盖进度
        if coverage_ratio > 0:
            cov_pct = int(coverage_ratio * 100)
            if coverage_ratio >= 0.8 and progress < 0.7:
                phase_hint += f"\n【覆盖率修正】已有 {cov_pct}% 的维度被覆盖，进度超前。可以开始收敛或深入未充分讨论的维度。"
            elif coverage_ratio <= 0.3 and progress >= 0.5:
                phase_hint += f"\n【覆盖率修正】仅 {cov_pct}% 的维度被覆盖，进度落后。请优先切换到未覆盖维度，加速覆盖。"
            elif coverage_ratio <= 0.5 and progress >= 0.7:
                phase_hint += f"\n【覆盖率修正】仅 {cov_pct}% 的维度被覆盖，但轮次已过 {int(progress * 100)}%。必须立即切换到未覆盖维度。"

        # 每维度建议轮次
        dim_count = len(self._roadmap.mandatory_dimensions) if self._roadmap else 4
        rounds_per_dim = max(2, total_rounds // (dim_count + 1))  # +1 留给收尾

        coverage_text = ""
        if last_anchor_coverage:
            quality_map = {
                "deep": "深入回应",
                "surface": "表面回应",
                "token": "敷衍（只提了一句）",
                "ignored": "完全没回应",
                "unknown": "未知",
            }
            # 缓冲逻辑：连续低覆盖才升级，最多升级 2 次
            is_poor = last_anchor_coverage.quality in ("token", "ignored")
            if is_poor:
                self._consecutive_poor_coverage += 1
            else:
                self._consecutive_poor_coverage = 0
                self._consecutive_escalation = 0

            should_escalate = (
                self._consecutive_poor_coverage >= 2
                and self._consecutive_escalation < 2
            )
            if should_escalate:
                self._consecutive_escalation += 1

            escalate_text = "是（连续低覆盖，建议换方式提问）" if should_escalate else "否"

            coverage_text = f"""
=== 上一轮锚定问题回应检查 ===
锚定问题：{last_anchor_question}
回应质量：{quality_map.get(last_anchor_coverage.quality, last_anchor_coverage.quality)}
谁回应了：{', '.join(last_anchor_coverage.who_addressed) if last_anchor_coverage.who_addressed else '无人'}
需要升级：{escalate_text}"""

        # 获取当前维度信息（由代码状态机决定，注入 prompt）
        current_dim = self._get_current_dimension_info()

        # 上一维度讨论总结（维度切换过渡用）
        prev_dim_text = ""
        if previous_dimension_summary:
            prev_dim_text = f"""
=== 上一维度讨论总结 ===
{previous_dimension_summary}

请从上一维度的讨论立场出发，思考当前维度的问题。在锚定问题和 CoT 模板中
体现两个维度之间的自然关联，让讨论像呼吸一样过渡而非硬切。"""

        # 拔高信号：要求从细节中提炼抽象原则
        elevation_text = ""
        if should_elevate:
            elevation_text = f"""
=== ⚠️ 拔高信号（代码触发）===
{elevate_reason}

当前维度已讨论多轮，讨论可能过度聚焦于操作细节。你的锚定问题必须：
1. 从当前的具体讨论中提炼出一个更抽象的原则或模式
2. 用这个原则作为桥梁，让参与者从"怎么做"回到"为什么这么做"
3. 不要再追问操作细节——要追问底层逻辑

例如：如果讨论一直在"短信 vs 广播"上打转，你的问题应该是：
"在信息传递的所有方式中，什么原则决定了哪种方式在什么场景下有效？"
而不是："短信和广播哪个更好？" """

        # 近期 notice 去重
        notice_dedup_text = ""
        if recent_notices:
            notice_list = "\n".join(f"  - {n}" for n in recent_notices)
            notice_dedup_text = f"""
=== 近期主持人通知（避免重复）===
{notice_list}

⚠️ 你的 moderator_notice 必须与以上内容不同。如果需要继续强调同一方向，
必须换一种具体的切入点——例如从"关联场景"换为"用一个具体经历来说明"。"""

        action = f"""=== 讨论路线图（开局锁定，不可修改）===
{roadmap_text}

=== 当前维度（由代码状态机决定，不可修改）===
{current_dim}
{prev_dim_text}
{elevation_text}

=== 记录员本轮分析 ===
{round_analysis_text}
{coverage_text}
{notice_dedup_text}

=== 当前状态 ===
轮次：{round_num} / {total_rounds}（剩余 {rounds_left} 轮）
每维度建议轮次：{rounds_per_dim} 轮
上一轮锚定问题：{last_anchor_question or '（首轮）'}

=== 节奏提示 ===
{phase_hint}

你的职责：

1. **anchor_question + current_question**：生成本轮的核心问题。必须与当前维度的 core_question 直接对齐。严禁生成"你怎么看"——必须针对具体的分歧和代价进行对立式提问。如果上一轮问题被忽略或敷衍，换一种提问方式。

2. **moderator_notice**：场控通知（留空则不发）。grounding_needed 留 False，由系统自动判断。

3. **preferred_agents**：建议优先发言的参与者 ID（提升发言排序优先级，不限制其他人发言）。可以留空。

4. **anchor_coverage**：评估上一轮问题的回应质量。"""

        messages = build_strategist_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            archive=context.archive_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            action_instruction=action,
            language=language,
        )
        try:
            result = llm.chat_structured(messages, StrategyOutput)
            if result:
                self._last_anchor_question = result.anchor_question
                # 同步 current_question（如果 LLM 没填，用 anchor_question 兜底）
                if not result.current_question:
                    result.current_question = result.anchor_question
                logger.info(
                    f"[Strategist] 战略决策: "
                    f"question={result.current_question[:50]}..., "
                    f"preferred={result.preferred_agents}"
                )
            return result
        except Exception as e:
            logger.warning(f"[Strategist] 战略决策失败: {e}")
            return None

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    def _format_roadmap(self) -> str:
        """格式化路线图为可读文本。"""
        if not self._roadmap:
            return "（路线图未初始化）"

        parts = [f"核心追问：{self._roadmap.core_question}"]
        parts.append(f"探索顺序：{' → '.join(self._roadmap.dimension_sequence)}")
        parts.append("")
        for dim in self._roadmap.mandatory_dimensions:
            parts.append(f"【{dim.id}】{dim.label}")
            parts.append(f"  核心问题：{dim.core_question}")
            parts.append(f"  不可跳过原因：{dim.why_mandatory}")
            if dim.escape_valves:
                parts.append(f"  允许的切入角度：{', '.join(dim.escape_valves)}")
            parts.append("")

        return "\n".join(parts)

    def get_current_dimension(self) -> MandatoryDim | None:
        """获取当前正在探索的维度。"""
        if not self._roadmap:
            return None
        for dim in self._roadmap.mandatory_dimensions:
            if dim.id == self._last_dimension_id:
                return dim
        # 默认返回第一个
        return self._roadmap.mandatory_dimensions[0] if self._roadmap.mandatory_dimensions else None

    def set_current_dimension(self, dim_id: str) -> None:
        """设置当前维度 ID（由 salon.py 从 SessionController 注入）。"""
        self._last_dimension_id = dim_id

    def _get_current_dimension_info(self) -> str:
        """获取当前维度的格式化信息（注入 prompt）。

        由 SessionController 的 DimensionState 驱动，
        如果无 SessionController 则回退到路线图第一个维度。
        """
        if not self._roadmap:
            return "（路线图未初始化）"
        # 优先使用外部注入的维度 ID
        dim = None
        if self._last_dimension_id:
            dim = self.get_dimension_by_id(self._last_dimension_id)
        if not dim and self._roadmap.mandatory_dimensions:
            dim = self._roadmap.mandatory_dimensions[0]
        if not dim:
            return "（无维度信息）"
        return (
            f"维度 ID：{dim.id}\n"
            f"维度描述：{dim.label}\n"
            f"核心问题：{dim.core_question}\n"
            f"不可跳过原因：{dim.why_mandatory}"
        )

    def get_dimension_by_id(self, dim_id: str) -> MandatoryDim | None:
        """根据 ID 获取维度。"""
        if not self._roadmap:
            return None
        for dim in self._roadmap.mandatory_dimensions:
            if dim.id == dim_id:
                return dim
        return None

    # ------------------------------------------------------------------
    # V2 战略决策（议程图驱动）
    # ------------------------------------------------------------------

    def decide_strategy_v2(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        round_analysis_text: str,
        round_num: int,
        total_rounds: int,
        agenda_graph: 'AgendaGraph',
        last_anchor_question: str = "",
        last_anchor_coverage: AnchorCoverageCheck | None = None,
        language: str = "zh",
        previous_dimension_summary: str = "",
        should_elevate: bool = False,
        elevate_reason: str = "",
        recent_notices: list[str] | None = None,
        coverage_ratio: float = 0.0,
        compass_history: list[dict] | None = None,
        arc_phase_hint: str = "",
    ) -> StrategyOutputV2 | None:
        """V2 战略决策——议程图驱动，替代 cot_template。

        与 V1 的区别：
        - 输入：AgendaGraph 状态（而非 DimensionState）
        - 输出：StrategyOutputV2（current_question + discussion_intent + thinking_hints）
        - 不再生成 cot_template（参与者自主决定思考方式）
        - 支持 agenda_updates（增删/搁置节点）

        Args:
            context: 战略家的讨论上下文
            llm: LLM 客户端
            round_analysis_text: 记录员本轮分析的格式化文本
            round_num: 当前轮次
            total_rounds: 总轮次
            agenda_graph: 议程图实例
            last_anchor_question: 上一轮的问题
            last_anchor_coverage: 上一轮问题的回应检查
            language: 语言
            previous_dimension_summary: 上一维度讨论总结

        Returns:
            StrategyOutputV2 或 None（解析失败时）
        """
        rounds_left = total_rounds - round_num

        # 从议程图获取当前状态
        current_node = agenda_graph.get_current_node()
        current_question = current_node.question if current_node else "（无当前问题）"
        current_status = agenda_graph.get_status_summary()

        # 节奏阶段判断（结合轮次进度和实际维度覆盖率）
        progress = round_num / total_rounds
        if progress <= 0.3:
            phase_hint = "讨论前段。可以深入探索当前问题，让角色充分亮明立场。"
        elif progress <= 0.7:
            phase_hint = "讨论中段。核心探索期，如果当前问题已被充分回应，可以考虑推进。"
        else:
            phase_hint = "讨论后段。剩余轮次有限，优先覆盖未讨论的问题。"

        # 覆盖率修正
        if coverage_ratio > 0:
            cov_pct = int(coverage_ratio * 100)
            if coverage_ratio >= 0.8 and progress < 0.7:
                phase_hint += f"\n【覆盖率修正】已有 {cov_pct}% 的问题被覆盖，进度超前。可以开始收敛或深入未充分讨论的问题。"
            elif coverage_ratio <= 0.3 and progress >= 0.5:
                phase_hint += f"\n【覆盖率修正】仅 {cov_pct}% 的问题被覆盖，进度落后。请优先推进到未覆盖问题。"
            elif coverage_ratio <= 0.5 and progress >= 0.7:
                phase_hint += f"\n【覆盖率修正】仅 {cov_pct}% 的问题被覆盖，但轮次已过 {int(progress * 100)}%。必须立即推进到未覆盖问题。"

        # 覆盖质量（带缓冲逻辑）
        coverage_text = ""
        if last_anchor_coverage:
            quality_map = {
                "deep": "深入回应", "surface": "表面回应",
                "token": "敷衍", "ignored": "完全没回应", "unknown": "未知",
            }
            # 缓冲逻辑：连续低覆盖才升级，最多升级 2 次
            is_poor = last_anchor_coverage.quality in ("token", "ignored")
            if is_poor:
                self._consecutive_poor_coverage += 1
            else:
                self._consecutive_poor_coverage = 0
                self._consecutive_escalation = 0

            should_escalate = (
                self._consecutive_poor_coverage >= 2
                and self._consecutive_escalation < 2
            )
            if should_escalate:
                self._consecutive_escalation += 1

            escalate_text = "是（连续低覆盖，建议换方式提问）" if should_escalate else "否"

            coverage_text = f"""
=== 上一轮问题回应检查 ===
问题：{last_anchor_question}
回应质量：{quality_map.get(last_anchor_coverage.quality, last_anchor_coverage.quality)}
谁回应了：{', '.join(last_anchor_coverage.who_addressed) if last_anchor_coverage.who_addressed else '无人'}
需要升级：{escalate_text}"""

        # 上一维度总结
        prev_dim_text = ""
        if previous_dimension_summary:
            prev_dim_text = f"\n\n=== 上一问题讨论总结 ===\n{previous_dimension_summary}"

        # 拔高信号
        elevation_text = ""
        if should_elevate:
            elevation_text = f"""

=== ⚠️ 拔高信号（代码触发）===
{elevate_reason}

讨论可能过度聚焦于操作细节。你的 current_question 必须：
1. 从当前的具体讨论中提炼出一个更抽象的原则或模式
2. 用这个原则作为桥梁，让参与者从"怎么做"回到"为什么这么做"
3. 不要再追问操作细节——要追问底层逻辑"""

        # 近期 notice 去重
        notice_dedup_text = ""
        if recent_notices:
            notice_list = "\n".join(f"  - {n}" for n in recent_notices)
            notice_dedup_text = f"""

=== 近期主持人通知（避免重复）===
{notice_list}

⚠️ 你的 moderator_notice 必须与以上内容不同。如果需要继续强调同一方向，
必须换一种具体的切入点。"""

        # 议程图节点列表
        node_list = []
        for stage in agenda_graph.stages:
            node_list.append(f"\n【{stage.label}】{stage.core_question}")
            for nid in stage.nodes:
                node = agenda_graph.nodes.get(nid)
                if node:
                    marker = "→ " if node.status.value == "active" else "  "
                    node_list.append(f"{marker}[{node.status.value}] {node.question}")

        # 维度覆盖状态（让战略家看到全局进度）
        dim_coverage_lines = []
        for stage in agenda_graph.stages:
            stage_nodes = [
                agenda_graph.nodes[nid]
                for nid in stage.nodes
                if nid in agenda_graph.nodes
            ]
            covered = sum(
                1 for n in stage_nodes
                if n.status.value in ("covered", "well_covered")
            )
            total = len(stage_nodes)
            active = any(n.status.value == "active" for n in stage_nodes)
            if active:
                status = "🔵 讨论中"
            elif covered == total and total > 0:
                status = "✅ 已覆盖"
            elif any(n.status.value == "parked" for n in stage_nodes):
                status = "⏸️ 已搁置"
            else:
                status = f"⬜ 未覆盖({covered}/{total})"
            dim_coverage_lines.append(f"  {status} {stage.label}: {stage.core_question}")
        dim_coverage_text = f"""

=== 维度覆盖状态 ===
{chr(10).join(dim_coverage_lines)}
进度：{round_num}/{total_rounds} 轮

⚠️ 你应该关注未覆盖的维度。如果当前维度已充分讨论（多轮深入交锋后无新观点），
应通过 agenda_updates 推进到新维度，而不是继续在当前维度内生成递进子问题。"""

        # 罗盘历史注入
        compass_text = ""
        if compass_history:
            compass_lines = []
            for ch in compass_history[-2:]:
                r = ch.get("round", "?")
                a = ch.get("alignment", 0.5)
                c = ch.get("cross_talk", 0.5)
                m = ch.get("momentum", 0.5)
                compass_lines.append(f"  第{r}轮: alignment={a:.1f}, cross_talk={c:.1f}, momentum={m:.1f}")
            compass_text = f"""

=== 罗盘信号（来自主持人，最近 {len(compass_history[-2:])} 轮）===
{chr(10).join(compass_lines)}

轨迹校准规则：
- alignment 连续 < 0.5 → current_question 必须拉回原始话题
- momentum 连续 < 0.4 → current_question 必须制造碰撞（对立观点直接交锋或引入思想实验）
- cross_talk 连续 < 0.4 → thinking_hints 要求参与者引用他人观点再展开
- alignment >= 0.5 且 momentum >= 0.5 → 讨论在正轨上且有推进力，继续当前维度"""

        action = f"""=== 议程图状态 ===
{current_status}
{''.join(node_list)}
{dim_coverage_text}

=== 当前问题（由代码状态机决定）===
{current_question}
{prev_dim_text}
{elevation_text}

=== 记录员本轮分析 ===
{round_analysis_text}
{coverage_text}
{notice_dedup_text}
{compass_text}

=== 当前状态 ===
轮次：{round_num} / {total_rounds}（剩余 {rounds_left} 轮）
原始话题：{context.topic}

=== 节奏提示 ===
{phase_hint}
{f'''=== 叙事弧线 ===
{arc_phase_hint}
''' if arc_phase_hint else ''}你的职责：

1. **current_question**：生成当前要讨论的具体问题。必须是可回答的、有争议空间的。严禁生成"你怎么看"——必须针对具体的分歧和代价进行对立式提问。

2. **discussion_intent**：确定讨论意图（explore/contend/deepen/establish/synthesize）。

3. **thinking_hints**：仅在检测到具体问题时填写（中立的系统观察，不是内心独白）。大多数时候留 null。

4. **agenda_updates**：当你判断当前维度已充分讨论（多轮交锋后无新观点、参与者开始重复），应通过 agenda_updates 推进到未覆盖的维度。可以添加新节点（add）、搁置已完成的节点（park）、或激活已搁置的节点（unpark）。不要在同一个维度内无限生成递进子问题。

5. **moderator_notice**：场控通知（留空则不发）。grounding_needed 留 False，由系统自动判断。

6. **anchor_coverage**：评估上一轮问题的回应质量。

7. **topic_relevance**：评估最近讨论与原始话题的关联度（0.0-1.0）。0=完全无关，0.5=讨论衍生问题，1=直接讨论原始话题。"""

        messages = build_strategist_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            archive=context.archive_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            action_instruction=action,
            language=language,
        )
        try:
            result = llm.chat_structured(messages, StrategyOutputV2)
            if result:
                self._last_anchor_question = result.current_question
                logger.info(
                    f"[Strategist] V2 战略决策: "
                    f"question={result.current_question[:50]}..., "
                    f"intent={result.discussion_intent}, "
                    f"hints={len(result.thinking_hints) if result.thinking_hints else 0}, "
                    f"updates={len(result.agenda_updates)}"
                )
            return result
        except Exception as e:
            logger.warning(f"[Strategist] V2 战略决策失败: {e}")
            return None

    # ------------------------------------------------------------------
    # 向后兼容：保留旧接口，内部委托到新实现
    # ------------------------------------------------------------------

    def initialize_dimension_map(
        self, topic: str, llm: LLMClient, language: str = "zh",
    ) -> DimensionMapInit | None:
        """旧接口：初始化维度地图。内部委托到 initialize_roadmap。"""
        logger.info("[Strategist] 调用了旧接口 initialize_dimension_map，建议改用 initialize_roadmap")
        roadmap = self.initialize_roadmap(topic, llm, total_rounds=15, language=language)
        if not roadmap:
            return None
        # 转换为旧格式
        return DimensionMapInit(
            dimensions=[
                InitDimension(
                    id=d.id, label=d.label, rationale=d.core_question,
                    depends_on=[], type="core",
                )
                for d in roadmap.mandatory_dimensions
            ]
        )
