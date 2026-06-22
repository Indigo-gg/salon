from typing import TYPE_CHECKING, Any

from src.llm.common_prompts import (
    DISCUSSION_BEHAVIOR_RULES,
    GLUE_INSTRUCTION_TEMPLATE,
    SCENE_CONTEXT_GUIDE,
    SEARCH_GUIDANCE,
)

if TYPE_CHECKING:
    from src.memory.stream import Message


def _build_shared_system_prefix(topic: str, language: str) -> str:
    """构建所有 LLM 调用共享的系统提示前缀。

    这部分内容在同一轮的所有调用中完全相同（behavior_rules + lang_rule + topic），
    放在第一个 system message 中，便于 API 的自动前缀缓存命中。
    """
    lang_rule = "你必须用中文生成所有对话内容。" if language.startswith("zh") else "You MUST generate all your conversational responses in English."
    behavior_rules = DISCUSSION_BEHAVIOR_RULES.format(phase_speech_type_guidance="")
    return f"""你是沙龙讨论的参与者。

{behavior_rules}
**语言要求**：{lang_rule}

讨论主题：{topic}"""

# 保留向后兼容的引用
__all__ = [
    "DISCUSSION_BEHAVIOR_RULES",
    "build_hand_signal_prompt",
    "build_plan_prompt",
    "build_speak_prompt",
    "build_moderator_prompt",
    "build_strategist_prompt",
    "build_round_info",
    "build_summary_prompt",
    "build_episode_summary_prompt",
    "build_stream_speak_prompt",
    "build_intermediate_step_prompt",
]


def _build_phase_reflection(round_info: str) -> str:
    """根据轮次信息生成思考引导原则。

    设计原则：用开放式原则替代步骤清单。告诉角色"你需要想清楚什么"，
    而不是"你必须按 A→B→C 步骤执行"。让角色用自己的方式消化和回应。
    """
    if "最后一轮" in round_info or "总结陈词" in round_info:
        return (
            "在开口之前，先在心里消化上一位发言者说了什么，想清楚你同意什么、不同意什么。"
            "收束阶段尤其注意：不要假装解决了你实际上没有解决的分歧。"
        )
    elif "仅剩" in round_info or "后期阶段" in round_info:
        return (
            "在开口之前，先在心里消化上一位发言者说了什么，想清楚你同意什么、不同意什么。"
            "后期阶段注意聚焦：如果你没有新的东西可说，提问比附和更有价值。"
        )
    else:
        return (
            "在开口之前，先在心里消化上一位发言者说了什么，想清楚你同意什么、不同意什么。"
            "你的思考应该是你作为这个角色的真实内心活动——有情绪、有直觉、有犹豫，不是一份结构化报告。"
        )


def build_hand_signal_prompt(
    agent_name: str,
    topic: str,
    whiteboard_brief: str,
    recent_messages: list['Message'],
    round_info: str = "",
    language: str = "zh",
    last_round_summary: str = "",
) -> list[dict[str, str]]:
    """构建轻量级举手信号 prompt——只询问方向，不预设论点。

    Args:
        last_round_summary: 上一轮摘要文本（精简模式）。如果提供，不放入完整 recent_messages，
            只用摘要代替，大幅减少输入 token。
    """
    lang_rule = "你必须用中文生成所有对话内容。" if language.startswith("zh") else "You MUST generate all your conversational responses in English."

    system = f"""你是 {agent_name}，沙龙讨论的参与者。
你需要决定是否要在本轮发言，以及你的大致方向。
{lang_rule}

讨论主题：{topic}"""

    budget_note = ""
    if round_info:
        budget_note = f"\n\n{round_info}"

    messages = [{"role": "system", "content": system}]

    # 精简模式：用上轮摘要替代完整 recent_messages
    if last_round_summary:
        messages.append({"role": "user", "content": f"上轮讨论摘要：\n{last_round_summary}"})
    else:
        # 完整模式：放入近期对话流
        for msg in recent_messages:
            if msg.agent_name == agent_name:
                role = "assistant"
                content = f"[我之前的发言] {msg.content}"
            else:
                role = "user"
                content = f"[{msg.agent_name}] {msg.content}"
            if agent_name in msg.mentions:
                content = f"⚠️ [被提及] {content}"
            if msg.agent_role == "host":
                content = f"★ [主持人 / HOST] {msg.content}"
            messages.append({"role": role, "content": content})

    instruction = f"""当前白板：\n{whiteboard_brief}

根据目前的讨论，决定你是否要发言，以及大致方向。{budget_note}

注意：不要预先构思完整的论点。只需表达你的方向意向。

{SCENE_CONTEXT_GUIDE}

{SEARCH_GUIDANCE}"""

    messages.append({"role": "user", "content": instruction})
    return messages


# 保留旧名称的别名，便于渐进迁移
build_speak_intent_prompt = build_hand_signal_prompt


def build_plan_prompt(
    agent_name: str,
    core_text: str,
    topic: str,
    whiteboard: str,
    agent_memory: str,
    summarized_history: str,
    recent_messages: list['Message'],
    current_question: str,
    discussion_intent: str,
    dialogue_position: str,
    round_info: str,
    strategy_catalog: str,
    posture_library: str,
    language: str = "zh",
    claim_graph_summary: str = "",
    # 图谱驱动新增参数
    topology: str = "",
    focus_question: str = "",
    pressure_text: str = "",
) -> list[dict[str, str]]:
    """构建 Phase 1（路线决策）prompt。

    与 Phase 2 使用相同的对话上下文窗口（完整消息、摘要、白板），
    但额外提供策略目录、姿态库、笔记本等决策素材。
    输出纯文本格式的路线决策（非 JSON）。

    系统提示拆为两段：共享前缀（KV 缓存友好）+ agent 身份。
    """
    # --- system 1：共享前缀（所有调用相同，便于 API 缓存命中） ---
    shared_prefix = _build_shared_system_prefix(topic, language)

    # --- system 2：agent 身份 ---
    agent_identity = f"你是 {agent_name}。\n\n{core_text}"

    messages = [
        {"role": "system", "content": shared_prefix},
        {"role": "system", "content": agent_identity},
    ]

    # --- messages：与 Phase 2 相同的对话窗口 ---
    if summarized_history:
        messages.append({"role": "user", "content": f"早期讨论摘要：\n{summarized_history}"})

    for msg in recent_messages:
        if msg.agent_name == agent_name:
            role = "assistant"
            content = f"[我之前的发言] {msg.content}"
        else:
            role = "user"
            content = f"[{msg.agent_name}] {msg.content}"
        if agent_name in msg.mentions:
            content = f"⚠️ [被提及] {content}"
        if msg.agent_role == "host":
            content = f"★ [主持人 / HOST] {msg.content}"
        messages.append({"role": role, "content": content})

    # --- user：任务指令（最先） → 当前状况 → 参考菜单 ---
    parts = []

    # ① 任务指令 + 场景判断指南
    parts.append(
        "【任务】请规划你的本轮发言路线。你需要决定：\n"
        "- 采取什么修辞动作（策略）\n"
        "- 用什么切入角度（姿态）\n"
        "- 当前是什么场景（主场/客场/压力）\n"
        "- 需要什么素材\n"
        "- 你的修辞意图\n\n"
        "只做判断，不生成发言内容。\n\n"
        "【场景判断指南】\n"
        "你需要评估三个维度来判断当前场景：\n\n"
        "1. dimension（讨论特征）：\n"
        "   - abstract：讨论停留在抽象概念、理论推演、哲学命题层面\n"
        "   - evidence：讨论涉及具体数据、研究、事实、案例\n"
        "   - emotional：讨论涉及个人体验、情感、价值冲突\n"
        "   - convergence：讨论趋向共识，各方在收敛而非发散\n\n"
        "2. is_home_ground（主场判断）：\n"
        "   - 回想你的核心关切和认知本能（写在你的身份描述中）\n"
        "   - 如果当前话题直接落在你的核心论域内 → true（主场）\n"
        "   - 如果当前话题远离你的关切，你需要借用他人的框架 → false（客场）\n"
        "   - 例：马克思讨论经济基础是主场，讨论量子物理是客场\n"
        "   - 例：科学家讨论可验证的命题是主场，讨论纯粹价值判断是客场\n\n"
        "3. pressure_level（被挑战的压力）：\n"
        "   - low：没有人直接质疑你的论点，你是在自由发挥\n"
        "   - medium：有人隐含地反驳了你，或讨论方向与你的立场有张力\n"
        "   - high：有人点名挑战你的核心论点，你需要正面回应"
    )

    # ② 当前状况（决策依赖的核心信息）
    context_parts = []

    # 图谱驱动模式：拓扑图优先
    if topology:
        context_parts.append(f"=== 论点拓扑图（骨架）===\n{topology}")
        if focus_question:
            context_parts.append(f"本轮聚焦问题：{focus_question}")
        if pressure_text:
            context_parts.append(pressure_text)
    else:
        # 兼容模式：旧的白板+论证轨迹
        if whiteboard:
            context_parts.append(f"共享白板（讨论全景）：\n{whiteboard}")
        if agent_memory:
            context_parts.append(f"你的论证轨迹：\n{agent_memory}")
        if claim_graph_summary:
            context_parts.append(f"论点图谱（当前活跃主张）：\n{claim_graph_summary}")

    if current_question and not focus_question:
        context_parts.append(f"战略家的本轮问题：{current_question}")
    if discussion_intent:
        context_parts.append(f"讨论意图：{discussion_intent}")
    if dialogue_position:
        context_parts.append(f"对话位置：{dialogue_position}")
    if round_info:
        context_parts.append(round_info)
    if context_parts:
        parts.append("【当前状况】\n" + "\n\n".join(context_parts))

    # ③ 参考菜单
    if strategy_catalog:
        parts.append(f"【可选策略】\n{strategy_catalog}")
    if posture_library:
        parts.append(f"【姿态库】\n{posture_library}")

    # ④ 输出格式约束（纯文本，非 JSON）
    parts.append(
        "【输出格式】请严格按以下格式输出，每行一个字段，不要输出其他内容：\n"
        "speech_type: [Thesis/Dissent/Extend/New_Angle/Concede/Ask/Pass 选一]\n"
        "rhetorical_intent: [deconstruct/invite/ground/bridge/unsettle/crystallize 选一]\n"
        "posture: [姿态ID，或留空]\n"
        "needs_search: [true/false]\n"
        "target_claim_id: [你要回应的 Claim ID，或留空]\n"
        "reasoning: [一句话说明为什么选这个路线]"
    )

    final_instruction = "\n\n".join(parts)
    messages.append({"role": "user", "content": final_instruction})

    return messages


def build_speak_prompt(
    agent_name: str,
    soul_text: str,
    topic: str,
    whiteboard: str,
    summarized_history: str,
    recent_messages: list['Message'],
    current_question: str,
    round_info: str = "",
    language: str = "zh",
    use_native_thinking: bool = False,
    tool_descriptions: str = "",
    route_text: str = "",
    posture_instruction: str = "",
    phase_speech_type_guidance: str = "",
    # 图谱驱动新增参数
    topology: str = "",
    focus_question: str = "",
    pressure_text: str = "",
) -> list[dict[str, str]]:
    """构建 Phase 2（路线执行）prompt。

    不包含笔记本（已在 Phase 1 用于决策）、不包含 archive（当前未使用）。
    核心问题 + 路线约束放最前，参考信息居中，思考指令 + GLUE 放最后。

    系统提示拆为两段：共享前缀（KV 缓存友好）+ agent 身份 + 动态指导。
    """
    # --- system 1：共享前缀（所有调用相同，便于 API 缓存命中） ---
    shared_prefix = _build_shared_system_prefix(topic, language)

    # --- system 2：agent 身份 + 策略模块 + 动态语义相变指导 ---
    # 语义相变指令注入到 agent 身份中（变化部分，不放共享前缀）
    guidance_part = ""
    if phase_speech_type_guidance:
        guidance_part = f"\n\n{phase_speech_type_guidance}"

    agent_identity = f"你是 {agent_name}。\n\n{soul_text}{guidance_part}"

    messages = [
        {"role": "system", "content": shared_prefix},
        {"role": "system", "content": agent_identity},
    ]

    # --- messages：与 Phase 1 相同的对话窗口 ---
    if summarized_history:
        messages.append({"role": "user", "content": f"早期讨论摘要：\n{summarized_history}"})

    for msg in recent_messages:
        if msg.agent_name == agent_name:
            role = "assistant"
            content = f"[我之前的发言] {msg.content}"
        else:
            role = "user"
            content = f"[{msg.agent_name}] {msg.content}"
        if agent_name in msg.mentions:
            content = f"⚠️ [被提及] {content}"
        if msg.agent_role == "host":
            content = f"★ [主持人 / HOST] {msg.content}"
        messages.append({"role": role, "content": content})

    # --- user：核心问题 → 路线 → 参考 → 工具 → 思考 → GLUE ---
    parts = []

    # ① 图谱拓扑（骨架）+ 核心问题 + 压力注入
    if topology:
        parts.append(f"=== 论点拓扑图（骨架）===\n{topology}")
        effective_question = focus_question or current_question
        if effective_question:
            parts.append(
                f"【本轮聚焦问题】\n{effective_question}\n\n"
                f"你的发言应围绕这个问题展开。"
            )
        if pressure_text:
            parts.append(pressure_text)
    elif current_question:
        parts.append(
            f"【本轮核心问题——你必须围绕这个问题发言】\n{current_question}\n\n"
            f"大背景话题：{topic}\n\n"
            f"你的发言必须直接回应上面的【本轮核心问题】。"
            f"不要偏离到其他话题，不要重复你之前说过的观点。"
        )
    else:
        parts.append(
            f"现在是第 {round_info} 轮，轮到你发言了。\n"
            f"当前讨论主题：{topic}\n"
            f"请围绕这个主题发言，回应其他参与者的观点。"
        )

    # ② 路线约束（Phase 1 决策）
    if route_text:
        route_section = f"【本轮路线】\n{route_text}\n在这个框架内自由发言。不需要再做策略判断，直接思考和表达。"
        if posture_instruction:
            route_section += f"\n\n【当前姿态指令】\n{posture_instruction}"
        parts.append(route_section)

    # ③ 参考信息
    if whiteboard:
        parts.append(f"【共享白板（讨论全景）】\n{whiteboard}")

    # ④ 工具
    if tool_descriptions:
        parts.append(
            f"【可用工具】\n{tool_descriptions}\n"
            "在构思发言时，如果你发现需要对话中尚未出现的具体信息（研究数据、统计、案例），"
            "可以在 thought 中说明你需要搜索什么。系统会为你调用工具并返回结果。"
            "如果已有足够信息，直接发言，不要请求工具调用。"
        )

    # ⑤ 思考指示
    phase_reflection = _build_phase_reflection(round_info)
    if use_native_thinking:
        parts.append(
            "【原生思考指示】\n"
            f"{phase_reflection}\n"
            "然后直接输出你的发言。review 和 thought 字段可以简写或留空，主要精力集中在 speech 字段上。"
        )
    else:
        parts.append(
            "【认知卸载指示】\n"
            "在生成 JSON 响应时，利用 review 和 thought 字段帮自己想清楚：\n"
            f"- thought：你的第一人称心理活动。{phase_reflection}\n"
            "- review：简要梳理对话流中你在意的交锋点。\n"
            "然后直接写 speech。禁止在 thought 中罗列步骤清单。"
        )

    if round_info:
        parts.append(round_info)

    # ⑥ GLUE（最终防线）
    glue = GLUE_INSTRUCTION_TEMPLATE.format(role_name=agent_name)
    parts.append(glue)

    final_instruction = "\n\n".join(parts)
    messages.append({"role": "user", "content": final_instruction})

    return messages



def build_moderator_prompt(
    agent_name: str,
    soul_text: str,
    topic: str,
    whiteboard: str,
    archive: str,
    summarized_history: str,
    recent_messages: list['Message'],
    action_instruction: str,
    language: str = "zh",
    perception_data: str = "",
) -> list[dict[str, str]]:
    """构建主持人专用的议程决策 prompt，不包含 review/thought/speech 等发言字段的指示。

    系统提示拆为两段：共享前缀（KV 缓存友好）+ agent 身份。
    """
    # --- system 1：共享前缀（与参与者调用相同，便于 API 缓存命中） ---
    shared_prefix = _build_shared_system_prefix(topic, language)

    # --- system 2：agent 身份 ---
    agent_identity = f"你是 {agent_name}，沙龙讨论的主持人。\n\n{soul_text}"
    if archive:
        agent_identity += f"\n\n历史档案：\n{archive}"

    messages = [
        {"role": "system", "content": shared_prefix},
        {"role": "system", "content": agent_identity},
    ]

    if summarized_history:
        messages.append({"role": "user", "content": f"早期讨论摘要：\n{summarized_history}"})

    for msg in recent_messages:
        role = "assistant" if msg.agent_name == agent_name else "user"
        content = msg.content if role == "assistant" else f"[{msg.agent_name}] {msg.content}"
        if agent_name in msg.mentions:
            content = f"⚠️ [被提及] {content}"
        if msg.agent_role == "host":
            content = f"★ [主持人 / HOST] {msg.content}"
        messages.append({"role": role, "content": content})

    memory_parts = []
    if whiteboard:
        memory_parts.append(f"共享白板（你的导航）：\n{whiteboard}")

    memory_context = "\n\n".join(memory_parts) if memory_parts else ""

    # 感知数据摘要（由调用方生成，包含概念负荷、具体性、隐喻状态等）
    perception_section = ""
    if perception_data:
        perception_section = f"\n\n【感知数据摘要】\n{perception_data}"

    final_instruction = f"{memory_context}{perception_section}\n\n{action_instruction}".strip()
    messages.append({"role": "user", "content": final_instruction})

    return messages


def build_strategist_prompt(
    agent_name: str,
    soul_text: str,
    topic: str,
    whiteboard: str,
    archive: str,
    summarized_history: str,
    recent_messages: list['Message'],
    action_instruction: str,
    language: str = "zh",
) -> list[dict[str, str]]:
    """构建战略家专用的 prompt——不注入参与者的行为规则、反思指令和 GLUE。

    战略家是元组件，不参与讨论，只管理维度空间。它的 prompt 应该轻量、聚焦，
    避免被参与者专属的指令干扰推理注意力。
    """
    lang_rule = "你必须用中文生成所有内容。" if language.startswith("zh") else "You MUST generate all your content in English."

    system = f"""你是 {agent_name}，本次讨论的议题战略家。你不参与讨论，不评判观点对错，只管理讨论的维度空间。

{soul_text}

{lang_rule}

讨论主题：{topic}"""

    if archive:
        system += f"\n\n历史档案：\n{archive}"

    messages = [{"role": "system", "content": system}]

    if summarized_history:
        messages.append({"role": "user", "content": f"早期讨论摘要：\n{summarized_history}"})

    for msg in recent_messages:
        if msg.agent_name == agent_name:
            role = "assistant"
            content = f"[我之前的决策] {msg.content}"
        else:
            role = "user"
            content = f"[{msg.agent_name}] {msg.content}"
        if msg.agent_role == "host":
            content = f"★ [主持人 / HOST] {msg.content}"
        messages.append({"role": role, "content": content})

    memory_parts = []
    if whiteboard:
        memory_parts.append(f"共享白板：\n{whiteboard}")

    memory_context = "\n\n".join(memory_parts) if memory_parts else ""

    final_instruction = f"{memory_context}\n\n{action_instruction}".strip()
    messages.append({"role": "user", "content": final_instruction})

    return messages


def build_round_info(round_num: int, max_rounds: int, min_rounds: int, phase: str) -> str:
    """生成轮次预算信息字符串，注入 agent 的 prompt 中。"""
    rounds_left = max_rounds - round_num
    if phase == "CLOSING":
        return (
            f"[第 {round_num}/{max_rounds} 轮] 这是最后一轮。"
            "请给出你的总结陈词。概括你的核心立场，以及你在讨论中获得的任何让步或洞见。"
        )
    elif phase == "CONVERGENCE" or rounds_left <= 3:
        return (
            f"[第 {round_num}/{max_rounds} 轮] 仅剩 {rounds_left} 轮。"
            "聚焦你最重要的剩余观点。不要重复已知立场。"
            "如果没有新内容可说，简要表示同意或说明你的立场未变。"
        )
    elif round_num >= min_rounds and rounds_left <= max_rounds * 0.3:
        return (
            f"[第 {round_num}/{max_rounds} 轮] 讨论已进入后期阶段。"
            "尝试向结论推进，而不是开启新的话题线程。"
        )
    return ""


def build_summary_prompt(
    topic: str,
    messages_to_summarize: str,
) -> list[dict[str, str]]:
    system = "你是一位讨论摘要撰写者。请创建结构化的、忠实的摘要。"
    user = f"""将以下讨论片段总结为结构化格式。
每条摘要包含：发言者、目标（如果在回应某人）、态度类型、核心论点。

格式要求：
- [发言者] → [目标] [类型]: 核心论点
- 如果不是在回应某人，省略 → [目标] 部分
- 类型包括：Thesis, Dissent, Extend, New_Angle, Concede, Ask, Pass

讨论主题：{topic}

讨论内容：
{messages_to_summarize}"""

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_episode_summary_prompt(
    question: str,
    messages_to_summarize: str,
) -> list[dict[str, str]]:
    """问题集结束时的结构化摘要 prompt。"""
    system = "你是一个讨论摘要助手。请对以下围绕特定问题的讨论做结构化摘要。"
    user = f"""问题：{question}

讨论内容：
{messages_to_summarize}

请提取以下内容（200字以内）：
1) 涌现的立场（各方的主要观点）
2) 达成的共识（如果有的话）
3) 未解决的张力（分歧或未回答的问题）"""

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_stream_speak_prompt(
    agent_name: str,
    soul_text: str,
    topic: str,
    whiteboard: str,
    summarized_history: str,
    recent_messages: list['Message'],
    current_question: str,
    round_info: str = "",
    language: str = "zh",
    use_native_thinking: bool = False,
    route_text: str = "",
) -> list[dict[str, str]]:
    """构建流式发言 prompt，要求 LLM 直接输出纯文本发言内容（不含 JSON）。

    与 build_speak_prompt 共享相同的上下文结构，但输出格式为纯文本，
    适用于 SSE 流式传输场景。
    """
    phase_reflection = _build_phase_reflection(round_info)
    glue = GLUE_INSTRUCTION_TEMPLATE.format(role_name=agent_name)

    # --- system 1：共享前缀（KV 缓存友好） ---
    shared_prefix = _build_shared_system_prefix(topic, language)

    # --- system 2：agent 身份 + 策略模块 ---
    agent_identity = f"你是 {agent_name}。\n\n{soul_text}"

    if use_native_thinking:
        agent_identity += f"""

在开口说话之前，先在心里消化上一位发言者说了什么。
{phase_reflection}
然后直接输出你的发言。发言控制在 400 字以内，像一个有思想的人在聊天，不是在做报告。如果有需要回应的人，请使用 <mentions>名字1, 名字2</mentions> 标签。

{glue}"""
    else:
        agent_identity += f"""

使用以下 XML 标签：
1. <mentions>...</mentions>：这轮回应的角色名（没有则填无）。
2. <review>...</review>：简要梳理你在意的交锋点。
3. <thought>...</thought>：你的第一人称心理活动。{phase_reflection} 禁止罗列步骤清单。
4. <speech>...</speech>：你的正式发言，直接交锋，禁止指名道姓复述。400字以内，像聊天，不是做报告。

{glue}"""

    messages = [
        {"role": "system", "content": shared_prefix},
        {"role": "system", "content": agent_identity},
    ]

    if summarized_history:
        messages.append({"role": "user", "content": f"早期讨论摘要：\n{summarized_history}"})

    for msg in recent_messages:
        if msg.agent_name == agent_name:
            role = "assistant"
            content = f"[我之前的发言] {msg.content}"
        else:
            role = "user"
            content = f"[{msg.agent_name}] {msg.content}"
        if agent_name in msg.mentions:
            content = f"⚠️ [被提及] {content}"
        if msg.agent_role == "host":
            content = f"★ [主持人 / HOST] {msg.content}"
        messages.append({"role": role, "content": content})

    # --- user：核心问题 → 路线 → 参考 → 提示 ---
    parts = []

    if current_question:
        parts.append(
            f"【本轮核心问题】\n{current_question}\n\n"
            f"大背景：{topic}"
        )
    else:
        parts.append(f"当前讨论主题：{topic}")

    if route_text:
        parts.append(f"【本轮路线】\n{route_text}")

    if whiteboard:
        parts.append(f"【共享白板（讨论全景）】\n{whiteboard}")

    parts.append("注意：只需输出纯文本发言内容，不要输出 JSON。")

    if round_info:
        parts.append(round_info)

    final_instruction = "\n\n".join(parts)
    messages.append({"role": "user", "content": final_instruction})

    return messages


def build_intermediate_step_prompt(
    messages: list[dict[str, str]],
    tool_name: str,
    tool_input: dict,
    tool_output: str,
    step: int,
    max_steps: int,
) -> list[dict[str, str]]:
    """在工具调用后，构建下一步的 prompt，注入工具结果。

    不重新构建整个 prompt，而是在现有对话末尾追加工具结果和下一步指令。
    """
    import json as _json

    result_msg = (
        f"【工具调用结果】（第 {step + 1}/{max_steps} 步）\n"
        f"工具：{tool_name}\n"
        f"输入：{_json.dumps(tool_input, ensure_ascii=False)}\n"
        f"结果：\n{tool_output}\n\n"
        f"请根据以上工具结果，决定：\n"
        f"- 如果已有足够信息支撑你的发言，tool_call 留空（null），系统将要求你生成最终发言\n"
        f"- 如果还需要更多信息，请求新的工具调用"
    )

    new_messages = messages.copy()
    new_messages.append({"role": "user", "content": result_msg})
    return new_messages
