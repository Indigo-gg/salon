from __future__ import annotations

import logging
from enum import Enum
from typing import TYPE_CHECKING, Generator

from pydantic import BaseModel, Field, model_validator

from src.agents.soul import Soul
from src.config import SalonConfig
from src.core.claim_types import NewClaimDetail
from src.llm.prompts import (
    build_hand_signal_prompt,
    build_plan_prompt,
    build_speak_prompt,
    build_stream_speak_prompt,
    build_intermediate_step_prompt,
)

if TYPE_CHECKING:
    from src.llm.client import LLMClient
    from src.memory.stream import Message
    from src.tools import ToolRegistry

logger = logging.getLogger(__name__)


class DialoguePosition(str, Enum):
    """对话位置——角色在当前讨论中的位置状态。"""
    FIRST = "first"      # 本话题/节点首次发言
    NAMED = "named"      # 被点名/被提及后回应
    FOLLOW = "follow"    # 主动跟进当前讨论
    REJOIN = "rejoin"    # 沉默多轮后重新加入


def compute_dialogue_position(
    agent_id: str,
    agent_name: str,
    recent_messages: list['Message'],
    rounds_since_spoke: int = 0,
) -> DialoguePosition:
    """根据对话历史计算角色的对话位置。纯代码，不需要 LLM。"""
    # 检查最近 3 条消息中是否被提及
    for msg in recent_messages[-3:]:
        if agent_name in msg.mentions:
            return DialoguePosition.NAMED

    # 检查是否沉默多轮（3 轮以上没发言）
    if rounds_since_spoke >= 3:
        return DialoguePosition.REJOIN

    return DialoguePosition.FOLLOW


class ScenarioAssessment(BaseModel):
    """场景评估——帮自己判断当前的对话地形。"""

    dimension: str = Field(
        description="当前讨论的主要特征：abstract（抽象概念）/ evidence（事实数据）/ emotional（情感体验）/ convergence（趋向共识）"
    )
    is_home_ground: bool = Field(
        description="这个话题是否在你的核心论域内。"
        "例如：马克思讨论经济基础是主场，讨论量子物理是客场。"
    )
    pressure_level: str = Field(
        default="medium",
        description="你此刻被挑战的压力程度：low（无人直接质疑你）/ medium（有人隐含反驳）/ high（有人点名挑战你的核心论点）"
    )


class RouteDecision(BaseModel):
    """Phase 1 输出：发言路线决策。只做判断，不生成内容。"""

    speech_type: str = Field(
        description="你要采取的修辞动作。"
        "Thesis=提出明确立场 / Dissent=反驳他人论点 / Extend=在他人基础上推进 / "
        "New_Angle=引入全新视角 / Concede=承认对方有理 / Ask=提出真诚疑问 / Pass=本轮不发言"
    )
    posture: str = Field(
        default="",
        description="从你的姿态库中选择一个切入棱镜。ID 名称，如 concept_surgery。"
        "优先选择与上一轮不同的姿态。如果没有合适的姿态，留空。"
    )
    scenario: ScenarioAssessment = Field(
        description="对当前对话地形的评估。帮自己想清楚：这是什么性质的讨论？我在主场还是客场？压力多大？"
    )
    material_needed: str | None = Field(
        default=None,
        description="如果你需要具体素材（数据、案例、引用）来支撑本轮论点，在此说明需要什么。"
        "如果已有足够素材或不需要素材，留 null。"
    )
    rhetorical_intent: str = Field(
        description="你的修辞意图：deconstruct（拆解对方论证）/ invite（邀请他人参与）/ "
        "ground（把抽象拉回具体）/ bridge（连接不同观点）/ unsettle（动摇对方确信）/ crystallize（凝聚共识）"
    )
    needs_search: bool = Field(
        default=False,
        description="你是否需要搜索工具来获取对话中尚未出现的具体信息。只有当你确实缺少关键事实时才设为 true。"
    )
    reasoning: str = Field(
        default="",
        description="为什么选这个路线组合。一句话。"
    )
    # GMARA: 本轮要回应的 Claim ID（可选）
    target_claim_id: str | None = Field(
        default=None,
        description="如果你决定回应某个具体的 Claim，在此填写其 ID（如 'claim_003'）。"
        "如果你要提出全新主张或本轮不发言，留 null。"
    )


class SpeechOutput(BaseModel):
    review: str | None = Field(default=None, description="简要梳理对话流中你在意的交锋点。帮自己理清当前讨论的状态。")
    thought: str | None = Field(default=None, description="你的第一人称心理活动——作为这个角色，你此刻在想什么？有情绪、有直觉、有犹豫都可以。不是结构化报告，是内心独白。")
    speech: str = Field(description="你最终公开发表的发言内容。直接回应对方的论证，不要使用礼貌性垫词。")
    speech_type: str = Field(
        description="你的发言类型，必须与你的意图一致",
        json_schema_extra={"enum": ["Thesis", "Dissent", "Extend", "New_Angle", "Concede", "Ask", "Pass"]},
    )
    mentions: list[str] = Field(
        default_factory=list,
        description="你在这段发言中回应了谁的观点。必须填写具体的角色名（如 '惠子', '卡尔'），可以多个。"
        "如果你在回应某人的具体论点，必须填写此项，否则留空。"
    )
    next_direction: str = Field(
        default="",
        description="你下一步最想推进的方向，一句话。如果不确定可以留空。"
    )
    understood_claims: list[str] = Field(
        default_factory=list,
        description="帮自己想清楚：他到底在说什么？用你自己的话概括，不用术语。格式：'发言者名: 论点概括'。想清楚了再发言。"
    )
    stance_update: str | None = Field(
        default=None,
        description="帮自己想清楚：我在这件事上的立场是什么？一句话。如果修正了之前的立场也请说明。"
    )
    stance_confidence: str = Field(
        default="tentative",
        description="你对这个立场的确信程度",
        json_schema_extra={"enum": ["strong", "tentative", "conflicted"]},
    )
    target_claim: str | None = Field(
        default=None,
        description="帮自己想清楚：我到底在反驳什么？一句话概括。格式：'发言者名: 论点概括'。"
    )

    # --- GMARA 架构：结构化 Claim 操作（可选字段，阶段一新增） ---
    operation: str | None = Field(
        default=None,
        description="你对论点图谱的操作类型：thesis=提出新主张 / rebuttal=反驳 / "
        "extension=延伸 / concession=让步 / ignore=显式忽略（需说明理由）",
        json_schema_extra={"enum": ["thesis", "rebuttal", "extension", "concession", "ignore"]},
    )
    responds_to: str | None = Field(
        default=None,
        description="你正在回应的 Claim ID（如 'claim_003'）。如果是提出全新主张，留 null。"
    )
    new_claims: list[NewClaimDetail] = Field(
        default_factory=list,
        description="你在本次发言中提出的新主张列表。每项包含：content（核心主张）、"
        "epistemic_layer（认识论层级）、evidence（证据列表）、depends_on（依赖的 Claim ID）。"
    )
    ignore_reason: str | None = Field(
        default=None,
        description="当 operation='ignore' 时必须填写：irrelevant=无关 / trivial=琐碎 / "
        "already_addressed=已回应过 / malformed=逻辑不通",
        json_schema_extra={"enum": ["irrelevant", "trivial", "already_addressed", "malformed"]},
    )

    @model_validator(mode="after")
    def validate_conditional_required(self) -> "SpeechOutput":
        """条件必填验证：自动填充缺失的分析字段。

        采用静默自动填充策略（而非 raise ValueError），原因：
        - LLM 输出不符合 schema 的情况经常发生，raise 会触发 _extract_speech_from_error fallback
        - fallback 会丢失原始 speech_type，退化为 Extend，导致立场追踪系统产生缺失数据
        - 这些字段是辅助分析用的，缺失不应阻断发言生成
        """
        if self.speech_type in ("Thesis", "Dissent", "Concede") and not self.stance_update:
            object.__setattr__(self, "stance_update", "（未明确表达）")
        if self.speech_type == "Dissent" and not self.target_claim:
            object.__setattr__(self, "target_claim", "（未指明具体论点）")
        return self



class ToolCallRequest(BaseModel):
    """Agent 请求的工具调用。"""
    tool: str = Field(description="要调用的工具名称，如 'search'")
    input: dict = Field(default_factory=dict, description="工具输入参数")


class IntermediateStep(BaseModel):
    """Agent 工作循环中的中间步骤——思考 + 可选的工具调用请求。"""
    thought: str = Field(description="你的思考过程：目前掌握了什么信息，还需要什么，打算如何发言")
    tool_call: ToolCallRequest | None = Field(
        default=None,
        description="如果你需要调用工具来获取更多信息，填写此项。"
        "如果已有足够信息可以直接发言，留空(null)。"
    )


class HandSignal(BaseModel):
    """轻量级举手信号——只表达方向，不预设论点。

    注意：沙龙模式已改用规则引擎（IntentEngine），不再使用此 schema。
    此类仍被 debate/interview 模式的 generate_intent() 使用。
    以下字段在运行时未被消费（死代码）：want_to_speak, search_queries, topic_resonance。
    """
    want_to_speak: bool = Field(default=True, description="Whether I want to speak this round")
    energy: str = Field(
        default="medium",
        description="How strongly I want to speak",
        json_schema_extra={"enum": ["high", "medium", "low"]},
    )
    target: str | None = Field(
        default=None,
        description="Role name I want to respond to (null if new angle or no specific target)"
    )
    direction: str = Field(
        default="extend",
        description="One word: what I intend to do",
        json_schema_extra={"enum": ["thesis", "challenge", "extend", "new_angle", "concede", "ask", "summarize", "pass"]},
    )
    search_queries: list[str] = Field(
        default_factory=list,
        description="如果你的发言需要引用具体的研究数据、统计数字、历史事件或当代案例，"
        "在这里填写搜索关键词。例如：['fMRI default mode network meditation study', '细胞更新周期 研究']。"
        "不要用模糊记忆代替真实引用——如果不确定具体来源，就搜索。不需要搜索时留空。"
    )
    scene_context: str = Field(
        default="",
        description="你对当前讨论场景的判断，用于加载合适的思维策略。可选值："
        "'abstract'（讨论偏抽象/理论）、'evidence'（涉及数据/证据）、'emotional'（涉及情感/体验）、"
        "'home_ground'（在你的专业领域内）、'away_ground'（不在你的专业领域）、"
        "'convergence'（讨论即将收束）。如果没有特殊场景判断，留空。"
    )
    topic_resonance: str = Field(
        default="neutral",
        description="这个话题与你的核心关切的关系。"
        "'high' = 在我的主场，我能深入贡献；"
        "'neutral' = 可以用我的方法论来分析；"
        "'low' = 远离我的关切，但我可以找锚点。",
        json_schema_extra={"enum": ["high", "neutral", "low"]},
    )
    rhetorical_intent: str | None = Field(
        default=None,
        description="你这一轮的修辞目标。留空则系统自动推导。"
        "只有当你认为自动推导不准确时才填写。",
        json_schema_extra={"enum": ["deconstruct", "invite", "ground", "bridge", "unsettle", "crystallize"]},
    )

    @property
    def intent_type(self) -> str:
        """向后兼容旧代码：将 direction 映射回 intent_type 枚举值。"""
        _map = {
            "thesis": "Thesis",
            "challenge": "Dissent",
            "extend": "Extend",
            "new_angle": "New_Angle",
            "concede": "Concede",
            "ask": "Ask",
            "summarize": "Ask",
            "pass": "Pass",
        }
        return _map.get(self.direction, self.direction)

    @property
    def summary(self) -> str:
        """向后兼容旧代码：用 direction + target 代替 summary。"""
        target_str = f" → {self.target}" if self.target else ""
        return f"[{self.direction}]{target_str}"


# 保留旧名称的别名，便于渐进迁移
SpeakIntent = HandSignal


class DiscussionContext:
    def __init__(
        self,
        topic: str,
        recent_messages: list[Message],
        recent_messages_text: str,
        summarized_history: str,
        whiteboard_text: str,
        whiteboard_brief: str,
        archive_text: str,
        round_number: int,
        agent_memory_text: str = "",
        # 图谱驱动的新增字段
        topology: str = "",
        focus_question: str = "",
        pressure_text: str = "",
    ):
        self.topic = topic
        self.recent_messages = recent_messages
        self.recent_messages_text = recent_messages_text
        self.summarized_history = summarized_history
        self.whiteboard_text = whiteboard_text
        self.whiteboard_brief = whiteboard_brief
        self.archive_text = archive_text
        self.round_number = round_number
        self.agent_memory_text = agent_memory_text
        # 图谱驱动
        self.topology = topology
        self.focus_question = focus_question
        self.pressure_text = pressure_text


class BaseAgent:
    def __init__(self, agent_id: str, soul_path: str, config: SalonConfig):
        self.agent_id = agent_id
        if soul_path:
            self.soul = Soul.load(soul_path)
        else:
            self.soul = Soul(name=agent_id, role="participant", basic_profile="", personality_traits="", self_perception="", behavioral_principles="", raw_text="")
        self.name = self.soul.name
        self.role = "participant"
        self.config = config
        self._last_thinking: str = ""  # 最近一次发言的原生思维链（Mode A）

    def get_system_prompt(self) -> str:
        return self.soul.get_full_prompt()

    def generate_intent(self, context: DiscussionContext, llm: LLMClient, round_info: str = "") -> HandSignal:
        # 精简模式：intent context 中 summarized_history 存放上轮摘要
        # recent_messages 为空时，用 last_round_summary 替代
        last_summary = context.summarized_history if not context.recent_messages else ""
        messages = build_hand_signal_prompt(
            agent_name=self.name,
            topic=context.topic,
            whiteboard_brief=context.whiteboard_brief,
            recent_messages=context.recent_messages[-3:],
            round_info=round_info,
            language=self.config.discussion.language,
            last_round_summary=last_summary,
        )
        try:
            return llm.chat_structured(messages, HandSignal)
        except Exception as e:
            logger.warning(f"Failed to generate hand signal for {self.name}: {e}")
            return HandSignal(
                want_to_speak=False,
                energy="low",
                direction="pass",
                target=None,
            )

    def _plan_speech(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        round_info: str = "",
        discussion_intent: str = "",
        dialogue_position: str = "",
        current_question: str = "",
        claim_graph_summary: str = "",
    ) -> RouteDecision:
        """阶段1（路线决策）：综合判断发言路线。

        使用与阶段2相同的对话上下文窗口，输出纯文本格式的路线决策。
        使用 chat() 而非 chat_structured()，避免 JSON Schema 注入开销。
        """
        messages = build_plan_prompt(
            agent_name=self.name,
            core_text=self.soul.core_text,
            topic=context.topic,
            whiteboard=context.whiteboard_brief,
            agent_memory=context.agent_memory_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            current_question=current_question,
            discussion_intent=discussion_intent,
            dialogue_position=dialogue_position,
            round_info=round_info,
            strategy_catalog=self.soul.get_strategy_catalog(),
            posture_library=self.soul.get_postures_summary(),
            language=self.config.discussion.language,
            claim_graph_summary=claim_graph_summary,
            # 图谱驱动
            topology=context.topology,
            focus_question=context.focus_question,
            pressure_text=context.pressure_text,
        )

        try:
            raw = llm.chat(messages)
            decision = self._parse_route_decision(raw)
            logger.info(
                f"[{self.name}] 阶段1 决策: {decision.speech_type} | "
                f"姿态={decision.posture or '无'} | "
                f"场景={decision.scenario.dimension} | "
                f"主场={decision.scenario.is_home_ground} | "
                f"压力={decision.scenario.pressure_level} | "
                f"修辞={decision.rhetorical_intent}"
            )
            return decision
        except Exception as e:
            logger.warning(f"[{self.name}] 阶段1 决策失败: {e}，默认 Extend")
            return RouteDecision(
                speech_type="Extend",
                scenario=ScenarioAssessment(dimension="abstract", is_home_ground=True),
                rhetorical_intent="bridge",
            )

    @staticmethod
    def _parse_route_decision(raw: str) -> RouteDecision:
        """从 LLM 的纯文本输出中解析路线决策。"""
        import re

        def _extract(key: str, default: str = "") -> str:
            pattern = rf"(?:^|\n)\s*{key}\s*[:：]\s*(.+?)(?:\n|$)"
            m = re.search(pattern, raw, re.IGNORECASE)
            return m.group(1).strip() if m else default

        speech_type = BaseAgent._parse_speech_type(_extract("speech_type", "Extend"))
        rhetorical_intent = _extract("rhetorical_intent", "bridge")
        posture = _extract("posture", "")
        needs_search = _extract("needs_search", "false").lower() in ("true", "yes", "1")
        target_claim_id = _extract("target_claim_id", "")
        reasoning = _extract("reasoning", "")

        # 场景评估：从 reasoning 中推断，或使用默认值
        dimension = "abstract"
        is_home_ground = True
        pressure_level = "medium"
        # 尝试从输出中提取场景信息
        dim_match = re.search(r"dimension\s*[:：]\s*(\w+)", raw, re.IGNORECASE)
        if dim_match:
            dimension = dim_match.group(1).lower()
        home_match = re.search(r"is_home_ground\s*[:：]\s*(true|false)", raw, re.IGNORECASE)
        if home_match:
            is_home_ground = home_match.group(1).lower() == "true"
        pressure_match = re.search(r"pressure_level\s*[:：]\s*(\w+)", raw, re.IGNORECASE)
        if pressure_match:
            pressure_level = pressure_match.group(1).lower()

        return RouteDecision(
            speech_type=speech_type,
            posture=posture,
            scenario=ScenarioAssessment(
                dimension=dimension,
                is_home_ground=is_home_ground,
                pressure_level=pressure_level,
            ),
            rhetorical_intent=rhetorical_intent,
            needs_search=needs_search,
            target_claim_id=target_claim_id or None,
            reasoning=reasoning,
        )

    @staticmethod
    def _parse_speech_type(raw: str) -> str:
        """将 LLM 的文本响应解析为合法的 speech_type 枚举值。"""
        mapping = {
            "thesis": "Thesis", "dissent": "Dissent", "extend": "Extend",
            "new_angle": "New_Angle", "new angle": "New_Angle",
            "concede": "Concede", "ask": "Ask", "summarize": "Summarize",
            "pass": "Pass",
        }
        normalized = raw.strip().lower().replace('"', '').replace("'", "")
        return mapping.get(normalized, "Extend")

    # --- GMARA: Phase1→Phase2 一致性校验 ---

    # RouteDecision.speech_type → 允许的 SpeechOutput.operation 映射
    _PHASE_CONSISTENCY_MAP: dict[str, list[str]] = {
        "Thesis": ["thesis"],
        "Dissent": ["rebuttal"],
        "Extend": ["extension", "thesis"],
        "New_Angle": ["thesis", "extension"],
        "Concede": ["concession"],
        "Ask": ["thesis"],
        "Pass": [],  # Pass 不应产生 operation
    }

    def _enforce_phase_consistency(self, decision: RouteDecision, output: SpeechOutput) -> SpeechOutput:
        """校验 Phase2 的 operation 是否与 Phase1 的 speech_type 一致。

        不一致时用 Phase1 的结果覆盖 Phase2 的 operation（静默修正，不阻断）。
        同时检查角色约束（如果启用）。
        """
        if not output.operation:
            return output

        # 1. Phase1→Phase2 一致性校验
        allowed = BaseAgent._PHASE_CONSISTENCY_MAP.get(decision.speech_type, [])
        if allowed and output.operation not in allowed:
            logger.info(
                "Phase1→Phase2 一致性修正: speech_type=%s 允许 %s, 但 operation=%s → 修正为 %s",
                decision.speech_type, allowed, output.operation, allowed[0],
            )
            object.__setattr__(output, "operation", allowed[0])

        # 2. 角色约束校验（如果启用）
        role_type = getattr(self.soul, 'role_type', '')
        if role_type and hasattr(self.config, 'role_constraints') and self.config.role_constraints.enabled:
            presets = self.config.role_constraints.presets
            if role_type in presets:
                constraint = presets[role_type]
                forbidden = constraint.get("forbidden_operations", [])
                if output.operation in forbidden:
                    # 找一个允许的操作替代
                    allowed_ops = constraint.get("allowed_operations", [])
                    if allowed_ops:
                        replacement = allowed_ops[0]
                        logger.info(
                            "角色约束修正: role_type=%s 禁止 %s → 替换为 %s",
                            role_type, output.operation, replacement,
                        )
                        object.__setattr__(output, "operation", replacement)

        # 3. 如果 Phase1 指定了 target_claim_id 但 Phase2 没有，自动传递
        if decision.target_claim_id and not output.responds_to:
            object.__setattr__(output, "responds_to", decision.target_claim_id)

        return output

    def speak(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        round_info: str = "",
        tools: ToolRegistry | None = None,
        emit_event: callable | None = None,
        discussion_intent: str = "",
        dialogue_position: str = "",
        current_question: str = "",
        phase_speech_type_guidance: str = "",
        claim_graph_summary: str = "",
    ) -> SpeechOutput:
        """发言（两阶段）：阶段1 路线决策 → 阶段2 路线执行。

        Args:
            emit_event: 可选的事件回调，用于在工具调用过程中推送 SSE 事件到前端。
            discussion_intent: 讨论意图（来自战略家），用于分层 Soul 的 Layer 2 修饰加载。
            dialogue_position: 对话位置（first/named/follow/rejoin），用于微模块选择。
            current_question: 战略家制定的本轮具体讨论问题，作为发言的核心约束。
        """

        # --- 阶段1：路线决策（完整上下文 + 结构化输出） ---
        decision = self._plan_speech(context, llm, round_info, discussion_intent, dialogue_position, current_question, claim_graph_summary)
        speech_type = decision.speech_type

        # --- 阶段2：路线执行（代码组装 prompt + LLM 生成） ---

        # 构建本轮路线摘要（从 RouteDecision 组装）
        route_lines = [f"策略：{speech_type}"]
        # 策略简述
        if speech_type in self.soul.strategy_modules:
            module = self.soul.strategy_modules[speech_type]
            first_sentence = module.preamble.strip().split("。")[0].split("\n")[0]
            route_lines[0] = f"策略：{speech_type} — {first_sentence}"
        if decision.posture:
            posture_name = decision.posture
            posture_detail = self.soul.get_posture_instruction(decision.posture)
            if posture_detail:
                posture_name = f"{decision.posture}（{posture_detail[:30]}…）"
            route_lines.append(f"姿态：{posture_name}")
        # 场景
        scenario = decision.scenario
        ground_label = "主场" if scenario.is_home_ground else "客场"
        route_lines.append(f"场景：{scenario.dimension}，{ground_label}，压力 {scenario.pressure_level}")
        route_lines.append(f"修辞意图：{decision.rhetorical_intent}")
        if decision.material_needed:
            route_lines.append(f"素材方向：{decision.material_needed}")
        route_text = "\n".join(route_lines)

        # 加载策略模块 + modifiers（speech_type 由阶段1决定）
        scene_context = decision.scenario.dimension
        if decision.scenario.is_home_ground:
            scene_context += ",home_ground"
        else:
            scene_context += ",away_ground"
        soul_text = self.soul.build_prompt(
            speech_type=speech_type or None,
            scene_context=scene_context,
            discussion_intent=discussion_intent or None,
            dialogue_position=dialogue_position or None,
            energy=None,
            rhetorical_intent=decision.rhetorical_intent,
        )

        messages = build_speak_prompt(
            agent_name=self.name,
            soul_text=soul_text,
            topic=context.topic,
            whiteboard=context.whiteboard_brief,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            current_question=current_question,
            round_info=round_info,
            language=self.config.discussion.language,
            use_native_thinking=self.config.llm.use_native_thinking,
            tool_descriptions=tools.get_tool_descriptions() if tools and tools.has_tools() else "",
            route_text=route_text,
            posture_instruction=self.soul.get_posture_instruction(decision.posture) if decision.posture else "",
            phase_speech_type_guidance=phase_speech_type_guidance,
            # 图谱驱动
            topology=context.topology,
            focus_question=context.focus_question,
            pressure_text=context.pressure_text,
        )

        # 无工具：单步调用
        if not tools or not tools.has_tools():
            try:
                result = llm.chat_structured(messages, SpeechOutput)
                self._last_thinking = llm.last_structured_thinking
                # GMARA: Phase1→Phase2 一致性校验
                result = self._enforce_phase_consistency(decision, result)
                return result
            except Exception as e:
                logger.error(f"Failed to generate speech for {self.name}: {e}")
                fallback_speech = self._extract_speech_from_error(str(e))
                return SpeechOutput(
                    review=None, thought=None,
                    speech=fallback_speech, speech_type="Extend", mentions=[],
                )

        # 有工具：工作循环
        result = self._speak_with_tools(messages, llm, tools, emit_event)
        # GMARA: Phase1→Phase2 一致性校验
        result = self._enforce_phase_consistency(decision, result)
        return result

    def _speak_with_tools(self, messages: list[dict], llm: LLMClient, tools: ToolRegistry, emit_event: callable | None = None) -> SpeechOutput:
        """带工具调用的发言工作循环。

        工具调用历史存储在 self._last_tool_history 中，供调用方读取。
        """
        max_steps = 3
        tool_history: list[dict] = []
        self._last_tool_history = []  # 重置

        for step in range(max_steps):
            try:
                result = llm.chat_structured(messages, IntermediateStep)
            except Exception as e:
                logger.warning(f"IntermediateStep parse failed (step {step}): {e}")
                break

            # Agent 不需要工具，跳出循环准备生成最终发言
            if not result.tool_call:
                logger.info(f"{self.name} tool loop: no tool requested at step {step}, proceeding to speech")
                break

            # 执行工具调用
            tool_name = result.tool_call.tool
            tool_input = result.tool_call.input

            # 推送 SSE 事件：工具调用开始
            if emit_event:
                emit_event("tool_call", {
                    "agent_id": self.agent_id,
                    "agent_name": self.name,
                    "tool": tool_name,
                    "input": tool_input,
                    "status": "calling",
                })

            tool_output = tools.execute(tool_name, tool_input)
            tool_history.append({"tool": tool_name, "input": tool_input, "output": tool_output})
            logger.info(f"{self.name} tool call: {tool_name}({str(tool_input)[:80]}) -> {len(tool_output)} chars")

            # 推送 SSE 事件：工具调用完成
            if emit_event:
                emit_event("tool_call", {
                    "agent_id": self.agent_id,
                    "agent_name": self.name,
                    "tool": tool_name,
                    "input": tool_input,
                    "output_preview": tool_output[:200],
                    "status": "done",
                })

            # 注入工具结果，继续循环
            messages = build_intermediate_step_prompt(
                messages=messages,
                tool_name=tool_name,
                tool_input=tool_input,
                tool_output=tool_output,
                step=step + 1,
                max_steps=max_steps,
            )

        # 存储工具历史，供调用方读取
        self._last_tool_history = tool_history

        # 生成最终发言
        if tool_history:
            summary = "；".join(f"{h['tool']}({str(h['input'].get('queries', h['input']))[:30]})" for h in tool_history)
            final_note = f"\n\n【工具调用记录】你在本轮调用了以下工具：{summary}。请将获取的信息融入你的发言中。"
            messages = messages.copy()
            if messages and messages[-1]["role"] == "user":
                messages[-1] = {**messages[-1], "content": messages[-1]["content"] + final_note}
            else:
                messages.append({"role": "user", "content": final_note})

        try:
            result = llm.chat_structured(messages, SpeechOutput)
            self._last_thinking = llm.last_structured_thinking
            return result
        except Exception as e:
            logger.error(f"Failed to generate speech after tool loop for {self.name}: {e}")
            fallback_speech = self._extract_speech_from_error(str(e))
            return SpeechOutput(
                review=None, thought=None,
                speech=fallback_speech, speech_type="Extend", mentions=[],
            )

    def stream_speak(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        round_info: str = "",
        discussion_intent: str = "",
        dialogue_position: str = "",
        current_question: str = "",
        claim_graph_summary: str = "",
    ) -> Generator[str, None, None]:
        """流式发言（两阶段）：阶段1 路线决策 → 阶段2 流式生成。

        与 speak() 使用相同的两阶段结构，但不要求 JSON 输出。
        适用于 SSE 流式传输场景，笔记本更新由调用方另行处理。
        """

        # 阶段1：路线决策
        decision = self._plan_speech(context, llm, round_info, discussion_intent, dialogue_position, current_question, claim_graph_summary)
        speech_type = decision.speech_type

        # 构建路线摘要
        route_lines = [f"策略：{speech_type}"]
        if decision.posture:
            route_lines.append(f"姿态：{decision.posture}")
        scenario = decision.scenario
        ground_label = "主场" if scenario.is_home_ground else "客场"
        route_lines.append(f"场景：{scenario.dimension}，{ground_label}，压力 {scenario.pressure_level}")
        route_lines.append(f"修辞意图：{decision.rhetorical_intent}")
        route_text = "\n".join(route_lines)

        # 加载策略模块
        scene_context = decision.scenario.dimension
        if decision.scenario.is_home_ground:
            scene_context += ",home_ground"
        else:
            scene_context += ",away_ground"
        soul_text = self.soul.build_prompt(
            speech_type=speech_type or None,
            scene_context=scene_context,
            discussion_intent=discussion_intent or None,
            dialogue_position=dialogue_position or None,
            energy=None,
            rhetorical_intent=decision.rhetorical_intent,
        )

        messages = build_stream_speak_prompt(
            agent_name=self.name,
            soul_text=soul_text,
            topic=context.topic,
            whiteboard=context.whiteboard_brief,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            current_question=current_question,
            round_info=round_info,
            language=self.config.discussion.language,
            use_native_thinking=self.config.llm.use_native_thinking,
            route_text=route_text,
        )
        total_chars = sum(len(m.get("content", "")) for m in messages)
        logger.info(f"LLM call ({self.name}, round {context.round_number}): {len(messages)} messages, ~{total_chars} chars")
        try:
            yield from llm.chat_stream(messages)
        except Exception as e:
            logger.error(f"流式发言失败 ({self.name}): {e}")
            yield f"[{self.name}的发言生成遇到问题，请稍后重试]"

    def _extract_speech_from_error(self, error_text: str) -> str:
        """Try to extract speech content from a failed structured output."""
        # If error contains the raw response, try to extract speech from it
        if "Could not extract JSON" in error_text:
            # Get the raw response part after the colon
            parts = error_text.split("LLM response:", 1)
            if len(parts) > 1:
                raw = parts[1].strip().rstrip(".")
                # Try to find a "speech" field in the raw text
                import re
                speech_match = re.search(r'"speech"\s*:\s*"([^"]*)"', raw)
                if speech_match:
                    return speech_match.group(1)
                # If no speech field, use the raw text if it looks like content
                if len(raw) > 20 and not raw.startswith("{"):
                    return raw[:500]
        return f"[{self.name}的发言生成遇到问题，请稍后重试]"
