from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from src.agents.base import BaseAgent, DiscussionContext
from src.config import SalonConfig
from src.llm.prompts import build_moderator_prompt

if TYPE_CHECKING:
    from src.llm.client import LLMClient

logger = logging.getLogger(__name__)


class CompassSignal(BaseModel):
    """罗盘信号——主持人每轮输出的战术评估。

    三个维度各司其职：
    - alignment：讨论是否在正轨上 → 战略家用于检测跑题
    - cross_talk：参与者之间是否在交锋 → 主持人用于场控
    - momentum：讨论是否有推进力 → 战略家用于检测停滞
    """
    alignment: float = Field(
        ge=0.0, le=1.0, default=0.5,
        description="参与者是否在回答当前问题。1=直接回答有明确立场，0=完全跑题"
    )
    cross_talk: float = Field(
        ge=0.0, le=1.0, default=0.5,
        description="参与者之间是否在真正交锋。1=直接引用并回应，0=各说各话"
    )
    momentum: float = Field(
        ge=0.0, le=1.0, default=0.5,
        description="讨论是否有推进力。1=每轮引入新维度或推进共识，0=原地打转重复已有立场"
    )


def _derive_topic_status(compass: CompassSignal) -> str:
    """从罗盘信号自动派生 topic_status（仅用于日志兼容）"""
    if compass.alignment < 0.4:
        return "TRANSITION"
    if compass.alignment >= 0.6 and compass.momentum < 0.4:
        return "DEEP_DIVE"
    return "CONTINUE"


class AgendaDecision(BaseModel):
    """主持人的议题管理决策。

    职责边界（与战略家、规则引擎分工）：
    - 选人 → 规则引擎（IntentEngine）
    - 议程方向 → 战略家
    - 阶段判断 → PhaseState（代码状态机）
    - 讨论问题 → 战略家的 current_question
    主持人只负责：罗盘评估、场域感知、场控通知。
    """
    compass: CompassSignal = Field(
        default_factory=CompassSignal,
        description="罗盘信号：对本轮讨论质量的三维度评估"
    )
    notice: str = Field(
        default="",
        description="如果需要干预（如转移话题、警告、宣布进入尾声等），请填写通知内容。如果没有则为空。"
    )
    emotional_temperature: float = Field(
        default=0.5,
        description="你感知到的当前讨论的情绪温度。0=冷静理性、学术探讨；0.5=有情感投入但克制；1=高度情绪化、可能带有个人攻击。"
    )
    perceived_tension: str = Field(
        default="moderate",
        description="你感知到的对话张力。low=气氛平和、缺乏碰撞；moderate=正常的观点交流；high=激烈但有建设性的辩论；conflict=可能失控的对抗。",
        json_schema_extra={"enum": ["low", "moderate", "high", "conflict"]},
    )
    # 兼容字段
    topic_status: str = Field(default="CONTINUE", description="[兼容] 从 compass 自动派生，不由 LLM 填写")
    speakers: list[str] = Field(default_factory=list, description="[兼容] 由规则引擎填充，主持人不填")
    reject_intents: list[str] = Field(default_factory=list, description="[兼容] 已弃用")


class ModeratorAgent(BaseAgent):
    def __init__(self, agent_id: str, soul_path: str, config: SalonConfig):
        super().__init__(agent_id, soul_path, config)
        self.role = "moderator"
        self._current_phase = "OPENING"

    @property
    def phase(self) -> str:
        return self._current_phase

    def decide_agenda(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        speaker_summary: str = "",
        signal_injection: str = "",
        perception_data: str = "",
        round_num: int = 1,
    ) -> AgendaDecision:
        """议题管理：评估讨论状态，输出干预信号。

        不再负责选人（由规则引擎处理），只关注：
        - 话题是否需要转移或深入
        - 是否需要场控通知（偏题、人身攻击、进入尾声）
        - 情绪温度和张力感知

        Args:
            context: 讨论上下文
            llm: LLM 客户端
            speaker_summary: 本轮已确定的发言人及其优先级摘要（由规则引擎提供）
            signal_injection: 信号系统注入的文本
            perception_data: 感知数据
            round_num: 当前轮次
        """
        # 轮次状态说明
        has_history = bool(context.recent_messages)
        if round_num == 1 and not has_history:
            round_status = (
                f"【当前状态】这是第 {round_num} 轮。讨论刚刚开始，尚无任何发言记录。"
                "你不需要做节奏干预，只需要观察。\n\n"
            )
        else:
            round_status = f"【当前状态】这是第 {round_num} 轮。已有 {len(context.recent_messages)} 条近期发言记录。\n\n"

        current_question = ""
        if context.whiteboard_text:
            # 从白板中提取当前问题
            import re
            m = re.search(r'当前的焦点.*?-\s*(.+?)(?:\n|$)', context.whiteboard_text)
            if m:
                current_question = m.group(1).strip()[:200]

        action = (
            "你是沙龙的主持人/场域守护者。你的职责是：罗盘评估、维护讨论质量、发出场控通知。\n"
            "注意：发言顺序由规则引擎自动调度，议程方向由战略家负责。你只关注讨论的战术质量。\n"
            f"{round_status}"
            "审阅当前白板（Whiteboard）和最新讨论记录。\n\n"
            "## 罗盘检查（每轮必做，填写 compass 字段）\n\n"
            f"当前讨论问题：「{current_question}」\n\n"
            "评估本轮讨论的三个维度（每个 0.0-1.0）：\n\n"
            "1. **alignment**：参与者是否在回答上面的「当前讨论问题」？\n"
            "   - 1.0 = 直接回答，有明确立场\n"
            "   - 0.5 = 部分相关，引入了新角度但未直接回答\n"
            "   - 0.0 = 完全跑题，讨论的是另一个问题\n\n"
            "2. **cross_talk**：参与者之间是否在真正交锋？\n"
            "   - 1.0 = 直接引用他人观点并回应\n"
            "   - 0.5 = 有间接关联但未明确引用\n"
            "   - 0.0 = 各说各话，没有互动\n\n"
            "3. **momentum**：讨论是否在往前推进？\n"
            "   - 1.0 = 引入了新维度、推进了共识、或产生了质变\n"
            "   - 0.5 = 有深化但未突破\n"
            "   - 0.0 = 重复已有立场，没有新内容\n\n"
            "## 系统干预 (`notice`)\n"
            "只在以下情况发通知：\n"
            "- 讨论严重偏题\n"
            "- 有人身攻击\n"
            "- 需要宣布进入尾声\n"
            "- 战略家提供了场控通知（请直接传递）\n"
            "如果不需要干预，留空。\n\n"
            "## 场域感知\n"
            "如实评估 `emotional_temperature` 和 `perceived_tension`。\n\n"
            "## 规则\n"
            "- 重复判断：根据讨论的实际内容独立判断。「用新论据、新案例推进」不算重复。「用相同论据反复表达同一立场」才算重复。\n"
            "- 不要反复要求发言者'用具体场景举例'——讨论的抽象/具体层次由战略家决定。\n"
        )

        if speaker_summary:
            action += f"\n\n【本轮发言人（由规则引擎调度）】\n{speaker_summary}"

        # 外部注入的信号文本
        if signal_injection:
            action += f"\n\n{signal_injection}"

        messages = build_moderator_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            archive=context.archive_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            action_instruction=action,
            language=self.config.discussion.language,
            perception_data=perception_data,
        )

        try:
            decision = llm.chat_structured(messages, AgendaDecision)
            # topic_status 从 compass 自动派生，不依赖 LLM 输出
            decision.topic_status = _derive_topic_status(decision.compass)
            return decision
        except Exception as e:
            logger.warning(f"Moderator decision failed: {e}, using defaults")
            return AgendaDecision(
                notice="[系统提示] 本轮主持人决策由降级模式生成。",
            )

    # 保留旧接口兼容（debate/interview 模式仍使用）
    def decide_agenda_and_speakers(
        self,
        context: DiscussionContext,
        intents: dict[str, str],
        llm: LLMClient,
        min_speakers: int = 2,
        signal_injection: str = "",
        perception_data: str = "",
        round_num: int = 1,
        id_to_name: dict[str, str] | None = None,
    ) -> AgendaDecision:
        """旧接口兼容：debate/interview 模式仍使用此方法。"""
        import random

        id_to_name = id_to_name or {}
        intents_lines = []
        for aid, intent_summary in intents.items():
            if intent_summary:
                name = id_to_name.get(aid, "")
                name_hint = f"（{name}）" if name else ""
                intents_lines.append(f"- `{aid}`{name_hint} 申请发言: {intent_summary}")
        intents_text = "\n".join(intents_lines) if intents_lines else "（本轮无人举手）"

        num_participants = len(intents)
        has_history = bool(context.recent_messages)
        if round_num == 1 and not has_history:
            round_status = (
                f"【当前状态】这是第 {round_num} 轮。讨论刚刚开始，尚无任何发言记录。"
                "你看到的【举手意图】只是参与者表达想发言的方向意向，不是已发生的发言。"
                "你不需要做节奏干预或判断讨论状态，只需要分配发言顺序。\n\n"
            )
        else:
            round_status = f"【当前状态】这是第 {round_num} 轮。已有 {len(context.recent_messages)} 条近期发言记录。\n\n"

        action = (
            "你是沙龙的主持人/调度员。你的职责是：选人发言、发通知、拒绝跑题意图。\n"
            "注意：议程方向和内容质量由战略家负责，你只做战术调度。\n"
            f"{round_status}"
            "审阅当前白板（Whiteboard）、最新讨论记录，以及本轮所有选手的【举手意图】。\n\n"
            "## 做出调度判断\n"
            "1. **筛选与排序发言人 (`speakers`)**：评估各选手的意图，选出多位有价值的发言者。"
            f"本轮至少选 {min_speakers} 人（参与者 {num_participants} 人的一半+1），最多可选全部参与者。"
            "**不要只选 1 人——沙龙的意义在于多方对话，至少安排 2 人发言。**"
            "优先让能推进共识、提供新论据或提出尖锐反驳的人发言。如果你觉得某人很久没说话且意图不错，可以优先。\n"
            "**重要：`speakers` 字段必须填 agent ID（如 `participant_1`），不要填角色名字（如 苏老迪）。**\n"
            "2. **剔除捣乱者 (`reject_intents`)**：如果有人的意图完全跑题，或者只是复述废话，把他们的 Agent ID 放进 reject_intents。\n"
            "3. **系统干预 (`notice`)**：只在以下情况发通知：讨论严重偏题、有人身攻击、需要宣布进入尾声。如果战略家提供了场控通知，请直接传递。如果你判断不需要干预，留空。\n\n"
            "## 防止讨论失控的规则\n"
            "- 重复判断：根据讨论的实际内容独立判断是否在重复。「用新论据、新案例推进」不算重复。「用相同论据反复表达同一立场」才算重复。\n"
            "- 如果讨论严重偏题，在 notice 中温和但明确地拉回主线。\n"
            "- 如果有人连续发言 2 次以上且没有新内容，降低其优先级。\n"
            "- 不要反复要求发言者'用具体场景举例'——讨论的抽象/具体层次由战略家决定，不是你的职责。\n"
            f"【当前选手的举手意图】\n{intents_text}"
        )

        if signal_injection:
            action += f"\n\n{signal_injection}"

        messages = build_moderator_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            archive=context.archive_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            action_instruction=action,
            language=self.config.discussion.language,
            perception_data=perception_data,
        )

        try:
            # 旧模式仍使用包含 speakers 的决策
            from pydantic import BaseModel as _BM

            class _LegacyDecision(_BM):
                speakers: list[str] = Field(description="发言者列表")
                notice: str = Field(default="")
                reject_intents: list[str] = Field(default_factory=list)
                emotional_temperature: float = Field(default=0.5)
                perceived_tension: str = Field(default="moderate")

            raw = llm.chat_structured(messages, _LegacyDecision)
            if len(raw.speakers) < min_speakers:
                all_aids = [aid for aid in intents.keys() if intents[aid]]
                for aid in all_aids:
                    if aid not in raw.speakers:
                        raw.speakers.append(aid)
                    if len(raw.speakers) >= min_speakers:
                        break
            return AgendaDecision(
                notice=raw.notice,
                emotional_temperature=raw.emotional_temperature,
                perceived_tension=raw.perceived_tension,
            )
        except Exception as e:
            logger.warning(f"Moderator decision failed: {e}, falling back to random")
            valid_aids = [aid for aid in intents.keys() if intents[aid]]
            random.shuffle(valid_aids)
            return AgendaDecision(
                notice="[系统提示] 本轮主持人决策由降级模式生成。",
            )
