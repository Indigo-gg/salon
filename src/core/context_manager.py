from __future__ import annotations

from typing import TYPE_CHECKING

from src.agents.base import BaseAgent, DiscussionContext
from src.config import SalonConfig
from src.core.claim_graph import ClaimGraph

if TYPE_CHECKING:
    from src.core.agenda_graph import AgendaGraph
    from src.memory import MemorySystem


def estimate_tokens(text: str) -> int:
    """Rough token estimate.
    - Chinese chars: ~1.5 tokens/char
    - English alphanumeric: ~0.3 tokens/char (word-level tokenization)
    - Punctuation/spaces/symbols: ~0.1 tokens/char
    """
    if not text:
        return 0
    chinese_chars = 0
    alpha_chars = 0
    other_chars = 0
    for c in text:
        if '一' <= c <= '鿿':
            chinese_chars += 1
        elif c.isalnum():
            alpha_chars += 1
        else:
            other_chars += 1
    return int(chinese_chars * 1.5 + alpha_chars * 0.3 + other_chars * 0.1)


class ContextManager:
    def __init__(self, config: SalonConfig):
        self.config = config
        self.allocation = config.context.allocation
        self.max_tokens = config.context.max_prompt_tokens

    def build_context(
        self,
        agent: BaseAgent,
        memory: MemorySystem,
        round_number: int,
        context_type: str = "speak",
        agenda_graph: AgendaGraph | None = None,
        claim_graph: ClaimGraph | None = None,
        focus_question: str = "",
        pressure_text: str = "",
    ) -> DiscussionContext:
        """为指定 Agent 构建上下文。

        Args:
            context_type: 上下文类型，决定组装哪些内容和使用哪个 token 预算。
                - "intent": 极简，topic + 白板焦点 + 最近 1 轮 + 上轮摘要
                - "speak": 精简，topic + 白板焦点 + 最近 2 轮 + 摘要 + 笔记本
                - "moderator": 较完整，topic + 全景白板 + 最近 2 轮 + 摘要
                - "scribe": 白板+近期，topic + 全景白板 + 最近 2 轮
        """
        ctx_config = self.config.context

        # 根据 context_type 选择 token 预算
        budget_map = {
            "intent": ctx_config.intent_max_tokens,
            "speak": ctx_config.speak_max_tokens,
            "moderator": ctx_config.moderator_max_tokens,
            "scribe": ctx_config.scribe_max_tokens,
        }
        max_tokens = budget_map.get(context_type, ctx_config.speak_max_tokens)

        # Topic（所有类型都需要）
        focus_entries = memory.whiteboard.sections.get("current_focus", [])
        topic_text = focus_entries[-1].content if focus_entries else ""

        # 白板视野分离
        whiteboard_text = memory.whiteboard.to_prompt_text(round_number)   # 全景（主持人/记录员）
        whiteboard_brief = memory.whiteboard.to_brief_prompt_text()        # 聚焦（参与者）

        # --- intent 模式：极简上下文 ---
        if context_type == "intent":
            last_summary = memory.stream.get_last_round_summary()
            recent = memory.stream.get_recent_round_messages(max_rounds=1)
            recent_text = "\n".join(m.to_prompt_line() for m in recent)
            # 白板焦点 + 上轮摘要 + 最近 1 轮消息，截断到预算
            sections = {
                "whiteboard": whiteboard_brief,
                "recent_messages": recent_text,
                "summarized_history": last_summary,
            }
            sections = self._truncate_to_budget(sections, max_tokens=max_tokens)
            return DiscussionContext(
                topic=topic_text,
                recent_messages=recent,
                recent_messages_text=sections["recent_messages"],
                summarized_history=sections["summarized_history"],
                whiteboard_text="",
                whiteboard_brief=sections["whiteboard"],
                archive_text="",
                round_number=round_number,
                agent_memory_text="",
            )

        # --- scribe 模式：白板全景 + 最近 2 轮 ---
        if context_type == "scribe":
            recent = memory.stream.get_recent_round_messages(max_rounds=2)
            recent_text = "\n".join(m.to_prompt_line() for m in recent)
            sections = {
                "whiteboard": whiteboard_text,
                "recent_messages": recent_text,
            }
            sections = self._truncate_to_budget(sections, max_tokens=max_tokens)
            return DiscussionContext(
                topic=topic_text,
                recent_messages=recent,
                recent_messages_text=sections["recent_messages"],
                summarized_history="",
                whiteboard_text=sections["whiteboard"],
                whiteboard_brief=whiteboard_brief,
                archive_text="",
                round_number=round_number,
                agent_memory_text="",
            )

        # --- moderator 模式：全景白板 + 最近 2 轮 + 摘要 ---
        if context_type == "moderator":
            recent = memory.stream.get_recent_round_messages(max_rounds=2)
            recent_text = "\n".join(m.to_prompt_line() for m in recent)
            summarized_history = memory.stream.get_summarized_history()
            sections = {
                "whiteboard": whiteboard_text,
                "recent_messages": recent_text,
                "summarized_history": summarized_history,
            }
            sections = self._truncate_to_budget(sections, max_tokens=max_tokens)
            return DiscussionContext(
                topic=topic_text,
                recent_messages=recent,
                recent_messages_text=sections["recent_messages"],
                summarized_history=sections["summarized_history"],
                whiteboard_text=sections["whiteboard"],
                whiteboard_brief=whiteboard_brief,
                archive_text="",
                round_number=round_number,
                agent_memory_text="",
            )

        # --- speak 模式（默认）：图谱拓扑 + 最近 2 轮 + 压力注入 ---
        recent = memory.stream.get_recent_round_messages(max_rounds=2)
        recent_text = "\n".join(m.to_prompt_line() for m in recent)

        # 图谱驱动模式：用拓扑摘要替代白板+论证轨迹+摘要历史
        if claim_graph is not None:
            topology = claim_graph.get_topology_for_agent(agent.agent_id)
            sections = {
                "topology": topology,
                "recent_messages": recent_text,
            }
            sections = self._truncate_to_budget(sections, max_tokens=max_tokens)
            return DiscussionContext(
                topic=topic_text,
                recent_messages=recent,
                recent_messages_text=sections["recent_messages"],
                summarized_history="",
                whiteboard_text="",
                whiteboard_brief="",
                archive_text="",
                round_number=round_number,
                agent_memory_text="",
                topology=sections["topology"],
                focus_question=focus_question,
                pressure_text=pressure_text,
            )

        # 兼容模式：无图谱时使用旧的白板+论证轨迹+摘要
        summarized_history = memory.stream.get_summarized_history()
        sections = {
            "recent_messages": recent_text,
            "summarized_history": summarized_history,
            "whiteboard": whiteboard_brief,
        }
        sections = self._truncate_to_budget(sections, max_tokens=max_tokens)

        used_arguments = self._compute_used_arguments(agent.agent_id, memory)
        agent_stack = memory.get_or_create_memory(agent.agent_id)
        agent_memory_text = agent_stack.to_prompt_text(
            used_arguments=used_arguments
        )

        current_node_id = agenda_graph.current_node_id if agenda_graph else None
        memory_injection = self._build_memory_injection(agent_stack, memory, current_node_id, agenda_graph)

        if memory_injection:
            if agent_memory_text:
                agent_memory_text += "\n\n" + memory_injection
            else:
                agent_memory_text = memory_injection

        return DiscussionContext(
            topic=topic_text,
            recent_messages=recent,
            recent_messages_text=sections["recent_messages"],
            summarized_history=sections["summarized_history"],
            whiteboard_text="",
            whiteboard_brief=sections["whiteboard"],
            archive_text="",
            round_number=round_number,
            agent_memory_text=agent_memory_text,
        )

    def _compute_used_arguments(self, agent_id: str, memory: MemorySystem) -> list[str]:
        """从白板 active_concepts × agent 历史发言中动态计算已使用的论据。"""
        concepts = [
            e.content for e in memory.whiteboard.sections.get("active_concepts", [])
            if not e.cold
        ]
        if not concepts:
            return []

        recent = memory.stream.get_recent_messages(max_rounds=3)
        used = []
        for msg in recent:
            if msg.agent_id == agent_id:
                for concept_raw in concepts:
                    # active_concepts 格式: "concept_name | introducer_name | round_N | active"
                    concept_name = concept_raw.split("|")[0].strip()
                    if concept_name and concept_name in msg.content:
                        used.append(concept_name)
        return list(set(used))

    def _build_memory_injection(
        self,
        agent_stack,
        memory: MemorySystem,
        current_node_id: str | None = None,
        agenda_graph: AgendaGraph | None = None,
    ) -> str:
        """构建 v2 记忆注入（立场图谱 + 未回应挑战 + 节点级上下文）。

        总量控制在 memory_injection.max_tokens 以内。
        """
        mi_config = self.config.memory_injection
        if not mi_config.enabled:
            return ""

        parts = []

        # 1. 立场图谱注入（从 ArgumentStack 的 PositionMap）
        #    优先使用当前节点 + 依赖节点的相关立场，降级到最近 N 个
        if hasattr(agent_stack, 'position_map') and agent_stack.position_map.stances:
            relevant_nodes = []
            if current_node_id:
                relevant_nodes.append(current_node_id)
                if agenda_graph:
                    relevant_nodes += agenda_graph.get_dependencies(current_node_id)
            if not relevant_nodes:
                relevant_nodes = list(agent_stack.position_map.stances.keys())[-mi_config.max_stances:]
            stance_text = agent_stack.position_map.to_prompt_text(relevant_nodes)
            if stance_text:
                parts.append(stance_text)

        # 2. 未回应挑战注入（从 ArgumentStack 的 ArgumentInventory）
        if hasattr(agent_stack, 'argument_inventory'):
            challenge_text = agent_stack.argument_inventory.to_prompt_text(limit=mi_config.max_challenges)
            if challenge_text:
                parts.append(challenge_text)

        # 3. 节点级共识/分歧注入（从白板按 node_id 过滤）
        if current_node_id:
            node_entries = memory.whiteboard.get_by_node(
                current_node_id,
                sections=["consensus", "disagreements"],
            )
            if node_entries:
                node_parts = ["【当前问题上的共识与分歧】"]
                for entry in node_entries:
                    node_parts.append(f"- [{entry.section}] {entry.content}")
                parts.append("\n".join(node_parts))

        if not parts:
            return ""

        result = "\n\n".join(parts)
        # 截断到配置的 token 上限
        max_tokens = mi_config.max_tokens
        tokens = estimate_tokens(result)
        if tokens > max_tokens:
            ratio = max_tokens / tokens
            max_chars = int(len(result) * ratio * 0.8)
            result = result[:max_chars] + "..."
        return result

    def _truncate_to_budget(self, sections: dict[str, str], max_tokens: int = 0) -> dict[str, str]:
        """截断各区段到预算内。

        Args:
            max_tokens: 总 token 预算。如果 > 0，按比例分配到各区段；
                        如果 == 0，使用默认的 allocation 配置。
        """
        alloc = self.allocation
        default_budget_map = {
            "recent_messages": alloc.recent_messages,
            "summarized_history": alloc.summarized_history,
            "whiteboard": alloc.whiteboard,
        }

        if max_tokens > 0:
            # 按各区段默认比例分配总预算
            total_default = sum(default_budget_map.get(k, 1000) for k in sections)
            budget_map = {}
            for key in sections:
                default = default_budget_map.get(key, 1000)
                budget_map[key] = int(max_tokens * default / total_default) if total_default > 0 else max_tokens
        else:
            budget_map = default_budget_map

        result = {}
        for key, text in sections.items():
            budget = budget_map.get(key, 1000)
            tokens = estimate_tokens(text)
            if tokens > budget:
                ratio = budget / tokens
                char_limit = int(len(text) * ratio * 0.9)
                if char_limit > 0:
                    if key == "recent_messages":
                        # For recent messages, we MUST keep the end (newest messages)
                        truncated = text[-char_limit:]
                        # Cut at first sentence boundary to avoid mid-sentence cuts at the start
                        for sep in ["\n\n", "\n", "。", ".", "！", "!", "？", "?"]:
                            first = truncated.find(sep)
                            if 0 <= first < char_limit * 0.5:
                                truncated = truncated[first + len(sep):]
                                break
                        result[key] = "...(truncated)\n" + truncated
                    else:
                        truncated = text[:char_limit]
                        # Cut at last sentence boundary to avoid mid-sentence cuts at the end
                        for sep in ["\n\n", "\n", "。", ".", "！", "!", "？", "?"]:
                            last = truncated.rfind(sep)
                            if last > char_limit * 0.5:
                                truncated = truncated[:last + len(sep)]
                                break
                        result[key] = truncated + "\n...(truncated)"
                else:
                    result[key] = ""
            else:
                result[key] = text

        return result
