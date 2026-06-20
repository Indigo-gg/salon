from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from src.agents.base import BaseAgent, DiscussionContext, SpeechOutput
from src.config import SalonConfig
from src.llm.prompts import build_speak_prompt
from src.models import AnchorCoverageCheck

if TYPE_CHECKING:
    from src.llm.client import LLMClient

logger = logging.getLogger(__name__)


class ArgumentSummary(BaseModel):
    """单个发言者的核心论点"""
    agent_id: str = Field(description="发言者 ID")
    core_claim: str = Field(description="一句话核心主张")
    key_metaphor: str | None = Field(default=None, description="本轮引入的关键比喻（如有）")
    responds_to: str | None = Field(default=None, description="回应了谁的什么观点")


class CoveredDimension(BaseModel):
    """维度覆盖记录（附证据）"""
    id: str = Field(description="维度 ID")
    confidence: str = Field(description="置信度", json_schema_extra={"enum": ["high", "low"]})
    evidence: str = Field(description="触发该维度的发言原句摘要或关键词")



class StanceFlag(BaseModel):
    """立场一致性校验标记。"""
    agent_id: str = Field(description="角色 ID")
    question_id: str = Field(description="关联的问题节点 ID")
    declared_stance: str = Field(description="角色自声明的立场")
    actual_argument: str = Field(description="角色实际的论证")
    inconsistency: str = Field(description="不一致的描述")


class RoundAnalysis(BaseModel):
    """记录员每轮输出的结构化分析"""
    arguments: list[ArgumentSummary] = Field(default_factory=list, description="每个发言者的核心论点")
    new_angles: list[str] = Field(default_factory=list, description="本轮出现的新讨论角度（不在已知维度中的）")
    covered_dimensions: list[CoveredDimension] = Field(default_factory=list, description="本轮触及了已知维度中的哪些（附证据）")
    convergence_hint: str = Field(default="", description="一句话：当前讨论是否有收敛趋势，为什么")
    anchor_coverage: AnchorCoverageCheck | None = Field(
        default=None,
        description="锚定问题回应检查（如果本轮有锚定问题）"
    )
    # v2 新增字段
    stance_inconsistencies: list[StanceFlag] = Field(
        default_factory=list,
        description="检测到的立场不一致：角色声明的立场与实际论证的偏差"
    )
    speech_episode_mapping: dict[str, list[str]] = Field(
        default_factory=dict,
        description="发言 ID -> [主归属问题节点 ID, ...交叉引用问题节点 ID]"
    )
    # 讨论健康度指标
    abstraction_drift: str = Field(
        default="stable",
        description="讨论的抽象层级变化趋势",
        json_schema_extra={"enum": ["ascending", "stable", "descending"]},
    )
    repetition_flag: bool = Field(
        default=False,
        description="本轮核心论点是否与前一轮高度重叠",
    )
    topic_relevance: str = Field(
        default="on_topic",
        description="本轮讨论是否仍围绕原题核心关切",
        json_schema_extra={"enum": ["on_topic", "tangent", "off_topic"]},
    )


class WhiteboardOperation(BaseModel):
    action: str = Field(
        description="操作类型",
        json_schema_extra={"enum": ["rewrite", "add", "clear_section", "delete"]}
    )
    section: str = Field(
        description="要操作的板块",
        json_schema_extra={"enum": ["current_focus", "discussion_phase", "consensus", "disagreements", "surprises", "active_concepts", "search_materials", "concept_load"]}
    )
    content: str = Field(default="", description="操作内容。如果是rewrite，请提供凝练的总结覆盖旧内容；如果是delete，提供要删除的完整旧内容以便匹配。clear_section不需要此字段。")
    node_id: str | None = Field(
        default=None,
        description="关联的议程图节点 ID。填写后该条目将关联到特定问题节点，用于节点级共识/分歧追踪。"
    )


class WhiteboardSync(BaseModel):
    operations: list[WhiteboardOperation] = Field(
        default_factory=list,
        description="需要对白板进行的操作，如果不需要更新则为空列表"
    )


class ScribeAgent(BaseAgent):
    def __init__(self, agent_id: str, soul_path: str, config: SalonConfig):
        super().__init__(agent_id, soul_path, config)
        self.role = "scribe"
    def generate_digest(
        self,
        topic: str,
        transcript_text: str,
        whiteboard_text: str,
        whiteboard_sections: dict,
        llm: LLMClient,
    ) -> str:
        """生成白板变更日志式的讨论纪要。"""
        # 构建每个板块的变更历史
        change_log_parts = []
        section_labels = {
            "current_focus": "当前焦点",
            "discussion_phase": "讨论阶段",
            "consensus": "共识",
            "disagreements": "分歧",
            "surprises": "意外发现",
        }

        for section_key, entries in whiteboard_sections.items():
            if not entries:
                continue
            label = section_labels.get(section_key, section_key)
            change_log_parts.append(f"### {label}")
            for entry in entries:
                change_log_parts.append(f"- [第{entry.round}轮, {entry.added_by}] {entry.content}")
            change_log_parts.append("")

        change_log = "\n".join(change_log_parts)

        system = "你是一位讨论纪要撰写者。请根据白板的变更记录，生成简洁的讨论纪要。"
        user = f"""讨论主题：{topic}

以下是白板各板块的完整变更记录（按时间顺序）：

{change_log}

请根据以上变更记录，生成一份简洁的讨论纪要，包含：
1. 讨论主线：议题如何从起点演进到终点（2-3句话）
2. 关键转折点：哪些轮次出现了重要的方向变化
3. 最终状态：讨论结束时的共识、分歧、搁置问题

不要重复白板的原始内容，而是提炼出叙事线索。控制在 300 字以内。"""

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            return llm.chat(messages)
        except Exception as e:
            logger.warning(f"Digest generation failed: {e}")
            return f"Digest generation failed: {e}"

    def generate_overview(
        self,
        topic: str,
        transcript_text: str,
        whiteboard_sections: dict,
        round_count: int,
        participant_names: list[str],
        llm: LLMClient,
    ) -> str:
        """基于白板各板块的最终状态，生成一份结构化的讨论总览。"""
        # 提取白板关键板块的最终内容
        wb_parts = []
        section_labels = {
            "consensus": "已达成的共识",
            "disagreements": "未解决的分歧",
            "surprises": "意外发现",
            "current_focus": "最终焦点",
        }
        for key, label in section_labels.items():
            entries = whiteboard_sections.get(key, [])
            active = [e for e in entries if not e.cold]
            if active:
                items = "\n".join(f"  - {e.content}" for e in active)
                wb_parts.append(f"**{label}**：\n{items}")

        whiteboard_summary = "\n\n".join(wb_parts) if wb_parts else "（白板无记录）"

        system = "你是一位讨论纪要撰写者。请根据白板最终状态和讨论记录，生成一份简洁的讨论总览。"
        user = f"""讨论主题：{topic}
参与人数：{len(participant_names)} 人（{', '.join(participant_names)}）
总轮次：{round_count} 轮

以下是白板各板块的最终状态：

{whiteboard_summary}

请生成一份结构化的讨论总览，严格按以下格式输出：

## 讨论总览

**主题**：{topic}

**核心成果**
- （2-5 条关键共识或结论，每条一行）

**遗留问题**
- （如果有未解决的分歧或搁置的议题，列出 1-3 条；如果没有则写"无"）

**亮点**
- （讨论中出现的 1-2 个精彩洞见或转折点；如果没有则写"无"）

要求：
1. 严格使用上述 Markdown 格式
2. 内容高度凝练，总计不超过 300 字
3. 只提取白板中已有的信息，不要凭空创造"""

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            return llm.chat(messages)
        except Exception as e:
            logger.warning(f"Overview generation failed: {e}")
            return f"## 讨论总览\n\n总览生成失败：{e}"

    def sync_whiteboard(self, context: DiscussionContext, llm: LLMClient, whiteboard_chars: int = 0, compression_threshold: int = 0) -> WhiteboardSync | None:
        action = (
            "你是沙龙的记录员（后台白板管理员）。你的绝对原则是：只更新白板，绝对不插话发言。\n"
            "回顾最近的讨论和当前白板状态。主动综合讨论的当前状态：\n"
            "1. current_focus（当前焦点）：大家这一秒正在围绕什么具体问题交锋？强制要求为【@某人，你的某观点如何解释XX？】这样的疑问句形式。\n"
            "   【待回答问题处理】如果 current_focus 中有标记为【待回答】的主持人问题，检查最近的发言是否有人直接回答了它。如果已有人回答，使用 rewrite 将其更新为新的焦点或删除【待回答】标记。如果仍无人直接回答，保留该标记，不要用其他焦点覆盖它。\n"
            "2. discussion_phase（讨论阶段）：讨论进行到了哪一步（如开场陈述、自由探索、深度交锋、收敛共识等）？\n"
            "3. 核心论点与分歧：是否有新共识形成？分歧点是否发生了转移？在添加任何新分歧之前，必须检查是否与已有焦点重合；如果重合，必须使用 `rewrite` 将其合并为一条最精准的描述，绝对禁止单纯追加（add）。\n"
            "【Diff & Merge 强制要求】：如果你发现白板中有任何过时的、已被解决的、或者冗长重复的内容，必须使用 `delete` 或 `rewrite` 操作将其清理。保持白板内容紧凑（子弹笔记风格）且具有高度的相关导向性。"
        )

        # 字数阈值压缩触发：注入压缩警告
        if compression_threshold > 0 and whiteboard_chars > compression_threshold:
            action += (
                f"\n⚠️ 【白板超载警告】当前白板活跃内容已达 {whiteboard_chars} 字，超过阈值 {compression_threshold} 字。"
                "请优先执行【压缩任务】：将冗长的学术描述压缩为精简的子弹笔记（Bullet Points），"
                "使用 `rewrite` 操作替换冗长条目，或使用 `delete` 删除已过时的内容。"
                "目标：将总字数压到阈值以下。"
            )

        # 概念账本维护指令
        action += (
            "\n\n【概念账本维护】\n"
            "检查最近3轮的发言，更新白板的 active_concepts 板块：\n"
            "- 如果有新的核心论点、主张或关键概念被明确提出，使用 add 添加。每条格式：`论点/概念名 | 引入者名 | 第N轮 | active`\n"
            "- 【表述原则】记录的是论点本身，不是修辞包装。如果一个观点只能用隐喻来表达而无法用直白语言概括，说明它还未被真正理解——不要将其记入概念清单。\n"
            "- 【定义追踪】当一个核心概念被多位发言者使用时，检查他们是否在说同一件事。如果定义不同，在概念条目中注明差异，格式：`概念名 | 定义A（发言者X, 第N轮）vs 定义B（发言者Y, 第M轮）| active`。如果定义存在实质性分歧（不同定义指向不同的主张或结论），必须同时在 disagreements 板块中添加一条记录，说明概念X在不同发言者那里含义不同。\n"
            "- 如果有概念已过时或被明确替代，使用 delete 移除\n"
            "- 如果某概念超过3轮未被任何人引用，在其状态中标记为 dormant\n"
            "- 保持清单精简，只保留当前讨论中仍然活跃或有参考价值的概念（最多10条）\n"
            "- 如果不需要更新，返回空操作列表即可"
        )

        # 证据提取指令
        action += (
            "\n\n【搜索证据提取】\n"
            "检查最近3轮的发言，如果有人引用了搜索结果中的具体数据、研究结论或事实（通常以括号标注出处域名为标志），"
            "将关键证据提取为精炼条目，使用 add 写入 search_materials 板块。每条格式：\n"
            "`[来源域名] 核心数据或结论（一句话，不超过50字）| 第N轮 引用者名`\n"
            "例如：`[jamanetwork.com] MBSR八周课程后焦虑量表得分下降30% | 第3轮 达文`\n"
            "只提取对后续讨论有引用价值的具体事实，不要提取通用知识或推理。"
            "如果 search_materials 中已有相同来源的条目，不要重复添加。"
            "如果不需要更新，返回空操作列表即可。"
        )

        messages = build_speak_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            current_question=action,
            language=self.config.discussion.language,
        )
        try:
            result = llm.chat_structured(messages, WhiteboardSync)
            if result is not None:
                ops = result.operations or []
                logger.info(f"[Scribe] LLM 返回 WhiteboardSync: {len(ops)} 个操作")
                for i, op in enumerate(ops):
                    logger.info(f"  [{i}] {op.action} → {op.section}: {op.content[:100]}...")
            else:
                logger.warning(f"[Scribe] chat_structured 返回 None")
            return result
        except Exception as e:
            logger.warning(f"Whiteboard sync failed: {e}")
            return None

    def analyze_round(
        self,
        context: DiscussionContext,
        llm: LLMClient,
        dimension_labels: list[str],
        anchor_question: str = "",
        language: str = "zh",
    ) -> RoundAnalysis | None:
        """每轮发言结束后运行，提取结构化论点和维度覆盖信息。

        Args:
            context: 记录员的讨论上下文（scribe 类型，含完整白板和最近发言）
            llm: LLM 客户端
            dimension_labels: 当前维度地图的 label 列表
            anchor_question: 本轮的锚定问题（如有），用于检查是否被回应
            language: 语言

        Returns:
            RoundAnalysis 或 None（解析失败时）
        """
        action = self._build_analysis_action(dimension_labels, anchor_question)

        messages = build_speak_prompt(
            agent_name=self.name,
            soul_text=self.soul.get_full_prompt(),
            topic=context.topic,
            whiteboard=context.whiteboard_text,
            summarized_history=context.summarized_history,
            recent_messages=context.recent_messages,
            current_question=action,
            language=language,
        )
        try:
            result = llm.chat_structured(messages, RoundAnalysis)
            if result:
                logger.info(
                    f"[Scribe] RoundAnalysis: {len(result.arguments)} args, "
                    f"{len(result.new_angles)} new angles, "
                    f"{len(result.covered_dimensions)} dims covered"
                )
            return result
        except Exception as e:
            logger.warning(f"Round analysis failed: {e}")
            return None

    def _build_analysis_action(self, dimension_labels: list[str], anchor_question: str = "") -> str:
        """构建记录员分析的 action instruction"""
        if dimension_labels:
            dim_list = "\n".join(f"  - {label}" for label in dimension_labels)
        else:
            dim_list = "  （尚未初始化）"

        anchor_section = ""
        if anchor_question:
            anchor_section = f"""

5. 检查锚定问题是否被回应：
   本轮锚定问题：{anchor_question}

   请判断：
   - was_addressed: 是否有发言者实质性回应了这个问题？（不是只提了一嘴，而是认真回答）
   - quality: 回应质量如何？
     - "deep"：深入分析，给出了具体论据或场景
     - "surface"：提到了但没有深入
     - "token"：只用一句话敷衍了一下，然后转向了其他话题
     - "ignored"：完全没有回应
   - who_addressed: 谁回应了（角色名列表）
   - evidence: 引用发言中的原句作为证据
   - needs_escalation: 如果 quality 是 "token" 或 "ignored"，设为 true"""

        return f"""你是本轮的记录员。请阅读本轮所有发言，输出结构化分析。

你需要做：
1. 提取每个发言者的核心主张（一句话）
2. 标记本轮是否引入了新的讨论角度（不在以下已知维度列表中的）
3. 标记本轮触及了以下已知维度中的哪些（附证据，confidence 为 high 或 low）
4. 一句话判断：当前讨论是否有收敛到某个狭窄方向的趋势
{anchor_section}
6. 立场一致性校验：
   对于每个发言者，对比他们本轮声明的立场（stance_update 字段）与实际论证内容。
   如果发现明显偏差（例如声明立场 A 但论证中实际支持 B），记录到 stance_inconsistencies。
   注意：仅在偏差明显时记录，措辞差异不算不一致。

已知维度列表：
{dim_list}

你不需要做：
- 判断讨论应该往哪个方向走
- 评判哪个观点更好
- 提出新的讨论问题

7. 讨论健康度判断：
   - abstraction_drift: 本轮讨论的抽象层级相比前一轮是上升（从细节中提炼原则）、
     稳定还是下降（进一步深入细节）？
     - "ascending": 角色们开始从具体案例中提炼一般性原则
     - "stable": 抽象层级与前一轮类似
     - "descending": 讨论进一步深入操作细节，离抽象原则更远
   - repetition_flag: 本轮的核心论点是否与前一轮高度重叠？
     如果超过半数发言者的核心主张与前一轮相同，设为 true。
   - topic_relevance: 本轮讨论是否仍然围绕原题的核心关切？
     - "on_topic": 紧扣原题
     - "tangent": 偏离了原题但在相关领域
     - "off_topic": 已经脱离原题

去重规则：
- 如果你发现的新角度与已知维度中的任何一个实质相同（只是措辞不同），
  不要标记为 new_angle，而是标记为对应维度的 covered。"""
