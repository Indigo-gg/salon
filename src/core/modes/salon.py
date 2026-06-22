"""沙龙模式策略：图谱驱动调度，信号系统辅助。

核心变更：ClaimGraph 替代 Strategist/Moderator 的图谱相关职责。
GraphPolicy（纯代码）替代 LLM 决策。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from src.agents.base import BaseAgent, DialoguePosition, compute_dialogue_position
from src.agents.moderator import ModeratorAgent
from src.agents.scribe import ScribeAgent
from src.agents.strategist import TopicStrategist
from src.core.graph_policy import GraphPolicy
from src.core.moderator_signal import ModeratorSignalSystem
from src.core.modes.base import DialogueModeStrategy, ModeContext
from src.core.round_monitor import RoundMonitor
from src.core.scheduling_state import SchedulingState
from src.core.session_controller import SessionController
from src.llm.prompts import build_round_info
from src.memory.stream import EpisodeTracker, Message

if TYPE_CHECKING:
    from src.agents.base import SpeechOutput

logger = logging.getLogger(__name__)


class SalonModeStrategy(DialogueModeStrategy):
    """沙龙模式：AI 主持人自动调度，参与者并发举手 → 主持人决策 → 串行发言。"""

    @property
    def name(self) -> str:
        return "salon"

    def setup(self, ctx: ModeContext) -> None:
        """初始化主持人、记录员、信号系统、调度状态。"""
        from pathlib import Path

        config_dir = Path(ctx.config.config_dir)
        souls_dir = config_dir / "souls"
        roles_dir = config_dir / "roles"

        # 主持人
        moderator_role_path = roles_dir / "moderator_role.md"
        moderator_role_text = moderator_role_path.read_text(encoding="utf-8") if moderator_role_path.exists() else ""
        ctx.moderator = ModeratorAgent("moderator", "", ctx.config)
        ctx.moderator.name = "主持人"
        ctx.moderator.role = "moderator"
        if moderator_role_text:
            ctx.moderator.soul.inject_role(moderator_role_text)

        # 记录员
        scribe_role_path = roles_dir / "scribe_role.md"
        scribe_role_text = scribe_role_path.read_text(encoding="utf-8") if scribe_role_path.exists() else ""
        ctx.scribe = ScribeAgent("scribe", "", ctx.config)
        ctx.scribe.name = "记录员"
        ctx.scribe.role = "scribe"
        if scribe_role_text:
            ctx.scribe.soul.inject_role(scribe_role_text)

        # 信号系统 + 调度状态
        ctx.round_monitor = RoundMonitor(ctx.config.monitor)
        ctx.scheduling_state = SchedulingState.from_config(ctx.config.monitor)
        ctx.scheduling_state.max_rounds = ctx.config.discussion.max_rounds
        ctx.signal_system = ModeratorSignalSystem(scheduling_state=ctx.scheduling_state)

        # 搜索工具
        if ctx.config.search.enabled and ctx.config.search.api_key:
            from src.tools.search import WebSearchTool, SearchTool
            from src.tools import ToolRegistry
            ctx.search_tool = WebSearchTool(
                api_key=ctx.config.search.api_key,
                max_results=ctx.config.search.max_results,
                proxy=ctx.config.search.proxy,
            )
            # 创建工具注册表，注册搜索工具
            ctx.tool_registry = ToolRegistry()
            ctx.tool_registry.register(SearchTool(ctx.search_tool))
            logger.info("SalonMode: WebSearchTool + ToolRegistry initialized")

        # 战略家
        strategist_role_path = roles_dir / "strategist_role.md"
        strategist_role_text = strategist_role_path.read_text(encoding="utf-8") if strategist_role_path.exists() else ""
        ctx.strategist = TopicStrategist("strategist", "", ctx.config)
        ctx.strategist.name = "战略家"
        ctx.strategist.role = "strategist"
        if strategist_role_text:
            ctx.strategist.soul.inject_role(strategist_role_text)

        # 初始化讨论路线图（锁定不可放弃的维度）
        self._init_roadmap(ctx)

        # 初始化聚合调度器（持有 DimensionState + PhaseState + QualityGate + AgendaGraph）
        if ctx.strategist and ctx.strategist.roadmap:
            # v2: 优先从磁盘恢复 AgendaGraph，否则从 roadmap 生成
            from src.core.agenda_graph import AgendaGraph as _AgendaGraph
            session_dir = ctx.session_manager.session_dir if ctx.session_manager else None
            saved_graph_path = str(session_dir / "agenda_graph.yaml") if session_dir else ""
            agenda_graph = _AgendaGraph.load_from_file(saved_graph_path) if saved_graph_path else None
            if agenda_graph:
                logger.info(f"[AgendaGraph] 从磁盘恢复: {len(agenda_graph.stages)} 阶段, {len(agenda_graph.nodes)} 节点")
            else:
                agenda_graph = self._build_agenda_graph(ctx.strategist.roadmap)
            ctx.session_ctrl = SessionController(
                roadmap=ctx.strategist.roadmap,
                config=ctx.config,
                scheduling_state=ctx.scheduling_state,
                agenda_graph=agenda_graph,
            )
            logger.info("SalonMode: SessionController initialized" + (" with AgendaGraph" if agenda_graph else ""))

        # 更新 all_agents（加入 moderator 和 scribe）
        ctx.all_agents = [ctx.moderator] + ctx.participants + [ctx.scribe]

        # 初始化各 agent 的论证栈 core_thesis（从 soul 文件中读取）
        for agent in ctx.participants:
            if agent.soul.core_thesis:
                ctx.memory.set_core_thesis(agent.agent_id, agent.soul.core_thesis)

        # 初始化问题集追踪器
        ctx.episode_tracker = EpisodeTracker()

        # GraphPolicy（图谱驱动决策引擎）
        ctx._graph_policy = GraphPolicy()

        logger.info("SalonMode: setup complete (moderator + scribe + strategist + signal system + GraphPolicy)")

    def _init_roadmap(self, ctx: ModeContext) -> None:
        """初始化讨论路线图（开局一次性，锁定不可放弃的维度）。"""
        if not ctx.strategist:
            return
        try:
            topic_sections = ctx.memory.whiteboard.sections.get("current_focus", [])
            topic = topic_sections[-1].content if topic_sections else ""
            if not topic:
                logger.warning("[Strategist] 无法初始化路线图：话题为空")
                return
            if ctx.token_tracker:
                ctx.token_tracker.set_context(agent_id="strategist", context_type="roadmap")
            try:
                roadmap = ctx.strategist.initialize_roadmap(
                    topic, ctx.llm,
                    total_rounds=ctx.config.discussion.max_rounds,
                    language=ctx.config.discussion.language,
                )
            finally:
                if ctx.token_tracker:
                    ctx.token_tracker.clear_context()
            if roadmap:
                logger.info(f"[Strategist] 路线图已初始化: {len(roadmap.mandatory_dimensions)} 个维度")
        except Exception as e:
            logger.warning(f"[Strategist] 路线图初始化失败: {e}")

    def _build_agenda_graph(self, roadmap) -> 'AgendaGraph | None':
        """从 DiscussionRoadmap 生成初始 AgendaGraph。"""
        try:
            from src.core.agenda_graph import AgendaGraph, AgendaNode, AgendaStage, NodeStatus

            graph = AgendaGraph(
                topic=roadmap.topic if hasattr(roadmap, 'topic') else "",
                core_question=roadmap.core_question,
            )

            # 为每个维度创建一个阶段，每个维度的核心问题作为一个节点
            for i, dim in enumerate(roadmap.mandatory_dimensions):
                stage = AgendaStage(
                    id=dim.id,
                    label=dim.label,
                    core_question=dim.core_question,
                )
                # 每个维度对应一个初始问题节点
                node = AgendaNode(
                    id=f"{dim.id}_q1",
                    question=dim.core_question,
                    parent_stage=dim.id,
                    exploration_order=i,
                )
                stage.nodes.append(node.id)
                graph.stages.append(stage)
                graph.nodes[node.id] = node

            # 设置第一个节点为活跃
            if graph.nodes:
                first_node = list(graph.nodes.values())[0]
                first_node.status = NodeStatus.ACTIVE
                graph.current_node_id = first_node.id

            logger.info(f"[AgendaGraph] 从路线图生成: {len(graph.stages)} 阶段, {len(graph.nodes)} 节点")
            return graph
        except Exception as e:
            logger.warning(f"[AgendaGraph] 生成失败: {e}")
            return None

    def execute_round(self, ctx: ModeContext) -> int:
        """完整的一轮：SessionController 推进 → 战略家 → 意图 → 信号 → 主持人 → 后处理 → 发言。"""
        import time as _time

        round_num = ctx.round_num + 1
        ctx.round_num = round_num
        ctx.session_manager.increment_round()

        # --- Phase 0: SessionController 推进（代码状态机驱动） ---
        anchor_quality = self._get_last_anchor_quality(ctx)
        if ctx.session_ctrl:
            interaction_density = self._calc_interaction_density(ctx)
            # 维度切换前注入当前维度总结（供新维度 CoT 引用）
            if ctx.last_round_analysis and ctx.last_round_analysis.convergence_hint:
                ctx.session_ctrl.set_dimension_summary(
                    ctx.last_round_analysis.convergence_hint
                )
            directive = ctx.session_ctrl.advance_round(
                round_num, anchor_quality, interaction_density,
                claim_graph=ctx.claim_graph,
            )
            ctx.current_directive = directive
            # 记录维度覆盖质量（来自上一轮记录员分析）
            self._record_dimension_coverage(ctx)
        else:
            directive = None

        # 使用 PhaseState 的阶段作为权威源
        current_phase = directive.phase if directive else (ctx.moderator.phase if ctx.moderator else "EXPLORATION")
        round_info = self._get_round_info(ctx, round_num, phase_override=current_phase)
        logger.info(f"[Round {round_num}] === 开始 === phase={current_phase}, dim={directive.dimension_id if directive else '?'}")

        # 维度切换过渡摘要：注入到 round_info 中，所有参与者可见
        if directive and directive.should_switch_dim:
            transition = self._build_transition_summary(ctx, directive, round_num)
            if transition:
                round_info = f"{transition}\n\n{round_info}"

        # --- Episode 生命周期管理 ---
        self._manage_episode_lifecycle(ctx, round_num, directive)

        # --- Phase 1: 图谱驱动焦点决策（替代 Strategist LLM + Moderator LLM） ---
        t0 = _time.time()
        graph_policy: GraphPolicy = getattr(ctx, '_graph_policy', None)
        current_qid = directive.dimension_id if directive else ""

        if graph_policy and ctx.claim_graph:
            focus = graph_policy.compute_round_focus(
                ctx.claim_graph, round_num,
                current_question_id=current_qid,
                current_phase=current_phase,
                dimension_id=directive.dimension_id if directive else "",
                dimension_label=directive.dimension_label if directive else "",
            )

            # 终止判断
            if not focus.should_continue:
                logger.info(f"[Round {round_num}] GraphPolicy: 讨论应结束")
                ctx.current_directive = directive
                return round_num

            # 发言优先级（含 claim-response 权重）
            scoring = graph_policy.compute_speaker_priority(
                ctx.claim_graph, ctx.participants, ctx.memory.stream,
                ctx.scheduling_state, focus.focus_question_id,
            )

            # 通知
            notice = focus.notice
        else:
            # 兼容模式：无图谱时使用旧的 IntentEngine
            focus = None
            scoring = self._compute_priority_scores(ctx, round_num)
            notice = ""

        logger.info(f"[Round {round_num}] Phase1 图谱决策完成: {len(scoring.scores)}人, 耗时{_time.time()-t0:.1f}s")
        if ctx._ended:
            return round_num

        # --- Phase 2: 信号计算（保留，补充图谱信号） ---
        t0 = _time.time()
        signals, raw_signals, control = self._compute_signals(ctx, round_num)
        ctx.last_raw_signals = raw_signals
        logger.info(f"[Round {round_num}] Phase2 信号计算完成: 耗时{_time.time()-t0:.1f}s")

        # --- Phase 3: 通知写入（替代主持人 LLM） ---
        if notice:
            print(f"\n[图谱通知] {notice}")
            notice_msg = Message(
                id=f"msg_sys_notice_{round_num}",
                round=round_num,
                timestamp=_now_iso(),
                agent_id="system",
                agent_name="System",
                agent_role="system",
                content=f"[图谱通知] {notice}",
                speech_type="system_notice",
                mentions=[a.name for a in ctx.participants],
            )
            ctx.memory.stream.add_message(notice_msg)
            ctx.transcript.write_message(notice_msg)
            if ctx.emit_event:
                ctx.emit_event("message", notice_msg.to_dict())

        # 记录决策到 history（简化版）
        ctx.decision_history.append({
            "round": round_num,
            "phase": current_phase,
            "speakers": scoring.ranked_ids[:len(ctx.participants)],
            "notice": notice,
            "focus_question": focus.focus_question_content if focus else "",
            "scores": {aid: round(s, 1) for aid, s in scoring.scores.items()},
        })

        # --- Phase 6: 串行发言 ---
        t0 = _time.time()
        ctx._current_focus = focus  # 供 _serial_speak 读取
        self._serial_speak(ctx, round_num, round_info, scoring)
        logger.info(f"[Round {round_num}] Phase6 串行发言完成: 耗时{_time.time()-t0:.1f}s")

        # GMARA: 推进 Claim Graph 存活轮数 + 检查共识晋升
        if ctx.claim_graph is not None:
            ctx.claim_graph.advance_all_survival()

        logger.info(f"[Round {round_num}] === 结束 ===")
        return round_num

    def should_continue(self, ctx: ModeContext) -> bool:
        # 检查轮次上限
        if ctx.round_num >= ctx.max_rounds:
            return False
        # 优先从 PhaseState 读取阶段（权威源）
        if ctx.session_ctrl and ctx.session_ctrl.phase.phase == "CLOSING":
            return False
        # 兼容：无 SessionController 时从 directive 读取
        if not ctx.session_ctrl and ctx.current_directive and ctx.current_directive.phase == "CLOSING":
            return False
        return True

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _get_round_info(self, ctx: ModeContext, round_num: int, phase_override: str | None = None) -> str:
        phase = phase_override or (ctx.moderator.phase if ctx.moderator else "EXPLORATION")
        return build_round_info(
            round_num=round_num,
            max_rounds=ctx.config.discussion.max_rounds,
            min_rounds=ctx.config.discussion.min_rounds,
            phase=phase,
        )

    def _get_last_anchor_quality(self, ctx: ModeContext) -> str:
        """从上一轮记录员分析中提取锚点回应质量。"""
        if ctx.last_round_analysis and ctx.last_round_analysis.anchor_coverage:
            return ctx.last_round_analysis.anchor_coverage.quality
        return "unknown"

    def _manage_episode_lifecycle(self, ctx: ModeContext, round_num: int, directive) -> None:
        """管理问题集（Episode）的创建和关闭。"""
        et = ctx.episode_tracker
        if not et or not directive:
            return

        prev_episode = et.get_current_episode()
        new_node_id = directive.dimension_id
        new_question = directive.current_question

        # 如果问题切换了，关闭旧 episode
        if prev_episode and prev_episode.question_id != new_node_id:
            et.close_episode(prev_episode.question_id, end_round=round_num - 1)
            logger.info(f"[Episode] 关闭问题集: {prev_episode.question_id} (rounds {prev_episode.start_round}-{round_num - 1})")
            # episode 结束时触发结构化摘要
            self._maybe_summarize_episode(ctx, prev_episode)

        # 如果没有当前 episode 或问题切换了，创建新 episode
        if not et.get_current_episode() or (et.get_current_episode() and et.get_current_episode().question_id != new_node_id):
            intent = getattr(ctx.last_strategy, 'discussion_intent', '') if ctx.last_strategy else ''
            et.create_episode(
                question_id=new_node_id,
                question=new_question or directive.dimension_label,
                intent=intent,
                start_round=round_num,
            )
            logger.info(f"[Episode] 创建问题集: {new_node_id} — {new_question[:50] if new_question else directive.dimension_label}")

    def _maybe_summarize_episode(self, ctx: ModeContext, episode) -> None:
        """问题集结束时触发结构化摘要。"""
        from src.llm.prompts import build_episode_summary_prompt

        et = ctx.episode_tracker
        if not et:
            return

        speeches = et.get_episode_speeches(episode.question_id, ctx.memory.stream)
        if not speeches or len(speeches) < 2:
            return

        text = "\n".join(f"{m.agent_name}: {m.content}" for m in speeches)
        summary_messages = build_episode_summary_prompt(episode.question, text)

        if ctx.token_tracker:
            ctx.token_tracker.set_context(context_type="episode_summary")
        try:
            summary = ctx.llm.chat(summary_messages)
            ctx.memory.stream.add_summary(summary, speeches[0].round, speeches[-1].round)
            logger.info(f"[EpisodeSummary] 问题集 {episode.question_id} 摘要完成 ({speeches[0].round}-{speeches[-1].round})")
        except Exception as e:
            logger.warning(f"[EpisodeSummary] 摘要失败: {e}")
        finally:
            if ctx.token_tracker:
                ctx.token_tracker.clear_context()

    def _update_agent_memory_from_speech(
        self, ctx: ModeContext, agent: BaseAgent, output: SpeechOutput, round_num: int,
    ) -> None:
        """发言后更新立场图谱和论证库存（v2 数据管线）。"""
        from src.memory.agent_memory import ArgumentEntry

        agent_stack = ctx.memory.get_or_create_memory(agent.agent_id)
        current_node_id = None
        if ctx.session_ctrl and ctx.session_ctrl.agenda_graph:
            current_node = ctx.session_ctrl.agenda_graph.get_current_node()
            if current_node:
                current_node_id = current_node.id

        # 1. 立场图谱更新（Thesis/Dissent/Concede 时有 stance_update）
        if output.stance_update and current_node_id:
            agent_stack.position_map.update(
                question_id=current_node_id,
                stance=output.stance_update,
                confidence=getattr(output, 'stance_confidence', 'tentative'),
                round_num=round_num,
            )

        # 2. 论证库存更新（所有实质性发言都记录）
        if output.speech_type != "Pass" and output.speech and len(output.speech) > 20:
            arg_type_map = {
                "Thesis": "thesis",
                "Dissent": "rebuttal",
                "Extend": "evidence",
                "Concede": "evidence",
                "New_Angle": "evidence",
                "Ask": "evidence",
            }
            agent_stack.argument_inventory.add(ArgumentEntry(
                question_id=current_node_id or "",
                argument=output.speech[:200],  # 截断到 200 字作为摘要
                argument_type=arg_type_map.get(output.speech_type, "evidence"),
                round_expressed=round_num,
            ))

        # 3. 挑战追踪（Dissent 时标记被挑战的论证）
        if output.speech_type == "Dissent" and output.target_claim:
            # 找到被挑战者的 ArgumentInventory
            # target_claim 格式："发言者名: 论点概括"
            target_name = output.target_claim.split(": ", 1)[0] if ": " in output.target_claim else ""
            if target_name:
                target_agent = next(
                    (a for a in ctx.participants if a.name == target_name), None
                )
                if target_agent:
                    target_stack = ctx.memory.get_or_create_memory(target_agent.agent_id)
                    target_stack.argument_inventory.mark_challenged(
                        challenger=agent.name,
                        target_claim=output.target_claim,
                        round_num=round_num,
                    )

    def _calc_interaction_density(self, ctx: ModeContext) -> float:
        """计算上一轮的互动密度（复用已有信号）。

        互动密度 = reference_density * 0.6 + stance_opposition * 0.4
        - reference_density: 参与者之间互相引用的比例
        - stance_opposition: 包含反对/反驳标记的比例

        返回 0-1 之间的值。默认 1.0（无数据时不干预维度切换）。
        """
        raw = getattr(ctx, 'last_raw_signals', None)
        if not raw:
            return 1.0
        ref = getattr(raw, 'reference_density', 0.0) or 0.0
        opp = getattr(raw, 'stance_opposition', 0.0) or 0.0
        return ref * 0.6 + opp * 0.4

    def _record_dimension_coverage(self, ctx: ModeContext) -> None:
        """将记录员分析的维度覆盖质量记录到 SessionController。"""
        if not ctx.session_ctrl or not ctx.last_round_analysis:
            return
        analysis = ctx.last_round_analysis
        current_dim_id = ctx.session_ctrl.dimension.current_dimension_id
        # 记录锚点覆盖质量（当前维度的直接回应）
        if analysis.anchor_coverage:
            ctx.session_ctrl.record_anchor_coverage(analysis.anchor_coverage.quality)
        # 记录维度覆盖（区分直接覆盖 vs 交叉共振）
        for dim in (analysis.covered_dimensions or []):
            quality = "deep" if dim.confidence == "high" else "surface"
            source = "direct" if dim.id == current_dim_id else "cross_pollination"
            ctx.session_ctrl.dimension.record_coverage(dim.id, quality, source=source)

    def _compute_priority_scores(self, ctx: ModeContext, round_num: int):
        """规则引擎：基于对话状态计算发言优先级（替代 LLM intent）。"""
        from src.core.intent_engine import compute_priority_scores as _compute

        strategist_preferred = []
        if ctx.last_strategy:
            strategist_preferred = getattr(ctx.last_strategy, 'preferred_agents', []) or []

        scoring = _compute(
            participants=ctx.participants,
            stream=ctx.memory.stream,
            scheduling_state=ctx.scheduling_state,
            strategist_preferred=strategist_preferred,
        )

        # 记录 score 到事件流（便于调试）
        if ctx.emit_event:
            score_summary = {aid: round(s, 1) for aid, s in scoring.scores.items()}
            ctx.emit_event("message", {
                "id": f"msg_scores_{round_num}",
                "round": round_num,
                "timestamp": _now_iso(),
                "agent_id": "system",
                "agent_name": "IntentEngine",
                "agent_role": "system",
                "content": f"[优先级评分] {score_summary}",
                "speech_type": "system_notice",
                "mentions": [],
            })

        return scoring

    def _compute_signals(self, ctx: ModeContext, round_num: int):
        """计算信号（旧系统 + 新系统）。"""
        recent_messages = ctx.memory.stream.get_recent_messages(max_rounds=3)
        topic_sections = ctx.memory.whiteboard.sections.get("current_focus", [])
        topic_text = topic_sections[-1].content if topic_sections else ""

        # 旧系统（intent_types 为空，不再由 LLM 生成）
        signals = ctx.round_monitor.compute(round_num, recent_messages, topic_text, intent_types=[])

        # 新系统
        participant_ids = [a.agent_id for a in ctx.participants]
        raw_signals = ctx.signal_system.compute_raw(
            round_num, recent_messages, topic_text,
            concept_registry=ctx.round_monitor._concept_registry,
            participant_ids=participant_ids,
        )
        control = ctx.signal_system.update(raw_signals)
        logger.info(f"Signal state: {ctx.signal_system.get_state_summary()}")

        return signals, raw_signals, control

    def _build_transition_summary(self, ctx: ModeContext, directive, round_num: int = 0) -> str:
        """维度切换时生成结构化过渡摘要，注入到所有参与者的 context。"""
        parts = ["## 维度过渡"]

        # 上一维度的结论（从 whiteboard 提取）
        wb = ctx.memory.whiteboard
        # 确保冷归档在此路径也被触发，避免过渡摘要包含过时条目
        wb._archive_stale_entries(round_num)
        consensus_entries = wb.sections.get("consensus", [])
        disagreement_entries = wb.sections.get("disagreements", [])

        if consensus_entries:
            active_consensus = [e for e in consensus_entries if not e.cold]
            if active_consensus:
                parts.append(f"已达成的共识：{active_consensus[-1].content}")

        if disagreement_entries:
            active_disagree = [e for e in disagreement_entries if not e.cold]
            if active_disagree:
                unresolved = [e.content for e in active_disagree[-3:]]
                parts.append(f"未解决的分歧：{'; '.join(unresolved)}")

        # 新维度信息
        parts.append(f"本轮讨论焦点：{directive.dimension_label}")
        if directive.current_question:
            parts.append(f"核心问题：{directive.current_question}")

        parts.append("请将你的发言从上一个议题自然过渡到新议题。不要重复上一个议题的细节。")

        return "\n".join(parts)

    def _build_perception_data(self, ctx: ModeContext, round_num: int, signals) -> str:
        """从信号数据生成精简感知摘要（主持人只做战术调度，不做内容质量判断）。"""
        parts = []

        # 概念负荷（保留，帮助主持人判断是否需要轮换发言人）
        active_concepts = ctx.round_monitor.get_active_concepts()
        concept_count = len(active_concepts)
        if concept_count > 0:
            concept_names = [c.name for c in active_concepts[:10]]
            status = "高" if concept_count > 8 else ("中" if concept_count > 5 else "低")
            parts.append(f"概念负荷：{status}（当前活跃概念 {concept_count} 个：{', '.join(concept_names)}）")

        # 搜索素材池（保留）
        search_entries = ctx.memory.whiteboard._get_active_entries("search_materials")
        if search_entries:
            parts.append(f"已有检索素材：{len(search_entries)} 条（优先复用，避免重复搜索）")

        # 注：抽象度检测、具体性检测已移除——由战略家负责判断
        # 注：隐喻追踪已移除——由记录员负责

        return "\n".join(parts) if parts else ""

    def _detect_metaphor_drift(self, ctx: ModeContext, round_num: int) -> str:
        """检测近5轮中被多人使用的隐喻，标记含义漂移。"""
        # 简单实现：统计近5轮中出现频率高的关键词
        # 完整实现需要语义分析，这里用频率作为近似
        recent = ctx.memory.stream.get_recent_messages(max_rounds=5)
        if not recent:
            return ""

        # 收集近5轮的所有发言文本
        from collections import Counter
        word_count: Counter = Counter()
        word_rounds: dict[str, set] = {}

        for msg in recent:
            if msg.speech_type in ("intent", "system_notice"):
                continue
            if not hasattr(msg, 'round') or msg.round < round_num - 4:
                continue
            # 简单分词：提取4字以上的中文词
            import re
            words = re.findall(r'[一-鿿]{4,}', msg.content)
            for w in words:
                word_count[w] += 1
                if w not in word_rounds:
                    word_rounds[w] = set()
                word_rounds[w].add(msg.round)

        # 找出在多轮中出现的高频词
        drift_words = []
        for word, count in word_count.most_common(20):
            if count >= 3 and len(word_rounds.get(word, set())) >= 2:
                drift_words.append(f"「{word}」({count}次/{len(word_rounds[word])}轮)")

        if drift_words:
            return "以下词在近期被频繁使用，注意含义是否漂移：" + "、".join(drift_words[:5])
        return ""

    def _moderator_decide(self, ctx: ModeContext, round_num: int, scoring=None, signals=None):
        """主持人 LLM 决策（纯议题管理，不选人）。"""
        signal_injection = ctx.signal_system.get_moderator_injection()

        # 注入战略家的场控通知（主持人只做传递）
        if ctx.last_strategy and ctx.last_strategy.moderator_notice:
            strategist_notice = f"【战略家通知】{ctx.last_strategy.moderator_notice}"
            signal_injection = f"{signal_injection}\n\n{strategist_notice}" if signal_injection else strategist_notice

        ctx_mod = ctx.context_manager.build_context(ctx.moderator, ctx.memory, round_num, context_type="moderator")

        # 精简感知数据
        perception_data = self._build_perception_data(ctx, round_num, signals)

        # 构建发言人摘要（供主持人参考，但不选人）
        speaker_summary = ""
        if scoring:
            id_to_name = {a.agent_id: a.name for a in ctx.participants}
            lines = []
            for aid in scoring.ranked_ids[:5]:
                detail = scoring.details.get(aid)
                if detail:
                    name = id_to_name.get(aid, aid)
                    flags = []
                    if detail.is_red_line:
                        flags.append("红牌保护")
                    if detail.is_preferred:
                        flags.append("战略家推荐")
                    if detail.was_asked:
                        flags.append("被提问")
                    flag_str = f" [{', '.join(flags)}]" if flags else ""
                    lines.append(f"- {name}: score={detail.score:.1f}{flag_str}")
            speaker_summary = "\n".join(lines)

        if ctx.token_tracker:
            ctx.token_tracker.set_context(agent_id="moderator", context_type="moderator")
        try:
            decision = ctx.moderator.decide_agenda(
                ctx_mod, ctx.llm,
                speaker_summary=speaker_summary,
                signal_injection=signal_injection,
                perception_data=perception_data,
                round_num=round_num,
            )
        finally:
            if ctx.token_tracker:
                ctx.token_tracker.clear_context()

        # 将规则引擎的 speaker 排序写入 decision.speakers（兼容后续流程）
        if scoring:
            decision.speakers = scoring.ranked_ids

        log_phase = ctx.current_directive.phase if ctx.current_directive else "?"
        logger.info(f"[Round {round_num}] 主持人决策: topic_status={decision.topic_status}, phase={log_phase}")

        # LLM 反馈
        ctx.signal_system.update_llm_feedback(
            emotional_temperature=decision.emotional_temperature,
            perceived_tension=decision.perceived_tension,
        )
        return decision

    def _post_process(self, ctx: ModeContext, round_num: int, decision, raw_signals, control, signals, scoring=None):
        """调度防线后处理。"""
        participant_ids = [a.agent_id for a in ctx.participants]
        min_speakers = len(ctx.participants) // 2 + 1

        ctx.scheduling_state.update(
            raw=raw_signals, control=control, round_num=round_num,
            speaker_ids=list(decision.speakers or []),
            all_agent_ids=participant_ids,
        )
        rounds_since_anchor = getattr(signals, 'rounds_since_anchor', 0)
        ctx.scheduling_state.update_anchor(round_num, rounds_since_anchor, decision.notice)

        # 战略约束：规则引擎已在 score 中处理了 preferred_agents 加分
        # 只需保留红牌保护和沉默保护（在 post_process 中处理）
        if scoring:
            ctx._forced_callouts = set()  # 不再有 forced_callouts
            logger.info(f"[Round {round_num}] 战略约束已由规则引擎处理")

        pre_pp_speakers = list(decision.speakers or [])
        current_phase = ctx.current_directive.phase if ctx.current_directive else "EXPLORATION"
        decision = ctx.scheduling_state.post_process(decision, ctx.participants, intents={}, min_speakers=min_speakers, current_phase=current_phase)
        if list(decision.speakers or []) != pre_pp_speakers:
            logger.info(f"[Round {round_num}] post_process 改变了 speakers: {pre_pp_speakers} -> {decision.speakers}")

        # Phase 2: 使用 PhaseState 作为 phase 唯一权威源（phase 已从 AgendaDecision 移除）
        if not ctx.current_directive and ctx.scheduling_state.should_force_closing(round_num, ctx.config.discussion.max_rounds):
            # 兼容无 SessionController 的情况
            closing_notice = "讨论时间已接近尾声，现在进入最终总结阶段。请各位给出核心立场的最终陈述。"
            decision.notice = (decision.notice + "\n" if decision.notice else "") + closing_notice
            logger.info(f"SchedulingState: forced CLOSING at round {round_num}")

        # 最终保底：确保至少 min_speakers 人发言
        min_sp = len(ctx.participants) // 2 + 1
        if len(decision.speakers or []) < min_sp:
            all_ids = [a.agent_id for a in ctx.participants]
            missing = [aid for aid in all_ids if aid not in (decision.speakers or [])]
            for aid in missing:
                if len(decision.speakers or []) >= min_sp:
                    break
                decision.speakers = list(decision.speakers or []) + [aid]
            logger.warning(f"[Round {round_num}] 最终保底: speakers 补充为 {decision.speakers}")

        return decision

    def _emit_decision(self, ctx: ModeContext, round_num: int, decision, signals, scoring=None):
        """记录决策到白板和事件。"""
        import dataclasses
        import json

        # 主持人 notice
        if decision.notice:
            print(f"\n[主持人场控] {decision.notice}")
            notice_msg = Message(
                id=f"msg_sys_notice_{round_num}",
                round=round_num,
                timestamp=_now_iso(),
                agent_id="moderator",
                agent_name="System",
                agent_role="system",
                content=f"[主持人场控] {decision.notice}",
                speech_type="system_notice",
                mentions=[a.name for a in ctx.participants],
            )
            ctx.memory.stream.add_message(notice_msg)
            ctx.transcript.write_message(notice_msg)
            if ctx.emit_event:
                ctx.emit_event("message", notice_msg.to_dict())

        # 战略家问题锚定：将战略家新生成的 current_question 写入 current_focus
        # 优先使用本轮战略家决策的 current_question（新数据），
        # 而非 RoundDirective.current_question（来自 AgendaGraph，可能是上一轮的）
        strategist_question = ""
        if ctx.last_strategy:
            strategist_question = (
                getattr(ctx.last_strategy, 'current_question', '')
                or getattr(ctx.last_strategy, 'anchor_question', '')
            )
        if not strategist_question and ctx.current_directive:
            strategist_question = ctx.current_directive.current_question
        if strategist_question:
            ctx.memory.whiteboard.update(
                section="current_focus",
                action="rewrite",
                content=strategist_question,
                round_num=round_num,
                added_by="strategist",
            )
            logger.info(f"[Strategist] 锚定当前问题到 current_focus: {strategist_question[:50]}")

        # 战略家状态写入白板：discussion_intent + moderator_notice + topic_relevance
        if ctx.last_strategy:
            intent = getattr(ctx.last_strategy, 'discussion_intent', '')
            notice = getattr(ctx.last_strategy, 'moderator_notice', '')
            relevance = getattr(ctx.last_strategy, 'topic_relevance', None)
            if intent or notice:
                parts = []
                if intent:
                    parts.append(f"讨论意图: {intent}")
                if notice:
                    parts.append(f"场控通知: {notice}")
                if relevance is not None:
                    parts.append(f"话题关联度: {relevance:.1f}")
                state_text = " | ".join(parts)
                ctx.memory.whiteboard.update(
                    section="strategist_state",
                    action="rewrite",
                    content=state_text,
                    round_num=round_num,
                    added_by="strategist",
                )
                logger.info(f"[Strategist] 状态写入白板: {state_text[:80]}")

        # 罗盘信号写入白板（每 5 轮写入趋势摘要）
        if hasattr(ctx, '_compass_history') and len(ctx._compass_history) >= 3 and round_num % 5 == 0:
            recent = ctx._compass_history[-3:]
            avg_a = sum(c["alignment"] for c in recent) / len(recent)
            avg_c = sum(c["cross_talk"] for c in recent) / len(recent)
            avg_m = sum(c["momentum"] for c in recent) / len(recent)
            compass_text = f"近3轮罗盘趋势: 对齐度={avg_a:.1f} 交锋度={avg_c:.1f} 推进力={avg_m:.1f}"
            if avg_a < 0.4:
                compass_text += " ⚠️讨论偏离主题"
            if avg_m < 0.4:
                compass_text += " ⚠️讨论停滞"
            ctx.memory.whiteboard.update(
                section="active_concepts",
                action="append",
                content=compass_text,
                round_num=round_num,
                added_by="system",
            )

        # 记录被驳回的意图（已弃用，保留兼容）
        if hasattr(decision, 'reject_intents') and decision.reject_intents:
            for rejected_id in decision.reject_intents:
                logger.info(f"Agent {rejected_id}'s intent was rejected by moderator.")

        # 决策事件（用于 /monitor）
        signals_dict = dataclasses.asdict(signals) if signals and dataclasses.is_dataclass(signals) else signals
        strategy_dim = ctx.current_directive.dimension_id if ctx.current_directive else None
        strategy_anchor = (getattr(ctx.last_strategy, 'anchor_question', None) or getattr(ctx.last_strategy, 'current_question', '')) if ctx.last_strategy else None
        strategy_switch = ctx.current_directive.should_switch_dim if ctx.current_directive else False
        event_phase = ctx.current_directive.phase if ctx.current_directive else "EXPLORATION"
        event = {
            "event": "round_decision",
            "round": round_num,
            "phase": event_phase,
            "speakers": decision.speakers or [],
            "rejected": [],  # 不再有 reject_intents 机制
            "strategy_dimension": strategy_dim,
            "strategy_anchor": strategy_anchor,
            "strategy_switch": strategy_switch,
            "notice": decision.notice,
            "emotional_temperature": decision.emotional_temperature,
            "perceived_tension": decision.perceived_tension,
            "compass": {
                "alignment": decision.compass.alignment,
                "cross_talk": decision.compass.cross_talk,
                "momentum": decision.compass.momentum,
            },
            "signals": signals_dict,
            "intents": {},  # intents 已由规则引擎替代
            "scores": {aid: round(s, 1) for aid, s in scoring.scores.items()} if scoring else {},
        }
        ctx.decision_history.append(event)
        logger.info(f"Decision: {json.dumps(event, ensure_ascii=False)}")

    def _emit_strategy_to_transcript(self, ctx: ModeContext, round_num: int, strategy) -> None:
        """将战略家决策完整持久化到 transcript。"""
        import json as _json

        strategy_data = {}
        # 通用字段
        strategy_data["moderator_notice"] = getattr(strategy, 'moderator_notice', None)
        strategy_data["grounding_needed"] = getattr(strategy, 'grounding_needed', False)
        strategy_data["preferred_agents"] = getattr(strategy, 'preferred_agents', [])
        strategy_data["anchor_coverage"] = None
        ac = getattr(strategy, 'anchor_coverage', None)
        if ac:
            strategy_data["anchor_coverage"] = {
                "was_addressed": ac.was_addressed,
                "quality": ac.quality,
                "who_addressed": ac.who_addressed,
                "evidence": ac.evidence,
                "needs_escalation": ac.needs_escalation,
            }

        # v2 字段
        if hasattr(strategy, 'current_question'):
            strategy_data["current_question"] = strategy.current_question
            strategy_data["discussion_intent"] = strategy.discussion_intent
            strategy_data["thinking_hints"] = strategy.thinking_hints
            strategy_data["agenda_updates"] = [
                {"action": u.action, "node_id": u.node_id, "question": u.question,
                 "merge_into": u.merge_into, "reason": u.reason}
                for u in (strategy.agenda_updates or [])
            ]
        # v1 字段
        elif hasattr(strategy, 'anchor_question'):
            strategy_data["anchor_question"] = strategy.anchor_question
            strategy_data["cot_template"] = getattr(strategy, 'cot_template', '')

        content = _json.dumps(strategy_data, ensure_ascii=False)
        msg = Message(
            id=f"msg_strategy_{round_num}",
            round=round_num,
            timestamp=_now_iso(),
            agent_id="strategist",
            agent_name="战略家",
            agent_role="strategist",
            content=content,
            speech_type="strategy_decision",
            mentions=[],
        )
        ctx.memory.stream.add_message(msg)
        ctx.transcript.write_message(msg)
        if ctx.emit_event:
            ctx.emit_event("message", msg.to_dict())
        logger.info(f"[Strategist] 决策已持久化: round={round_num}")

    def _serial_speak(self, ctx: ModeContext, round_num: int, round_info: str, decision):
        """被选中的参与者逐个发言（两阶段：阶段1确定类型 → 阶段2生成发言）。"""
        import time as _time

        speaker_ids = decision.speakers if hasattr(decision, 'speakers') and decision.speakers else (
            decision.ranked_ids[:len(ctx.participants)] if hasattr(decision, 'ranked_ids') else [a.agent_id for a in ctx.participants]
        )
        speakers = [
            a for aid in speaker_ids
            if (a := next((p for p in ctx.participants if p.agent_id == aid), None))
        ]
        logger.info(f"[Round {round_num}] _serial_speak: {len(speakers)}位发言者 {[s.name for s in speakers]}")

        breathing_hints = ctx.signal_system.get_participant_injection()

        # 图谱驱动：获取焦点问题和 GraphPolicy
        graph_policy: GraphPolicy = getattr(ctx, '_graph_policy', None)
        focus = getattr(ctx, '_current_focus', None)

        for speaker in speakers:
            # 每人发言前检查终止（优先）和暂停
            if ctx._ended:
                logger.info(f"[Round {round_num}] 检测到终止信号，跳过剩余发言")
                break
            if ctx._paused:
                logger.info(f"[Round {round_num}] 检测到暂停信号，等待恢复 ({speaker.name})")
                while ctx._paused and not ctx._ended:
                    _time.sleep(0.5)
                if ctx._ended:
                    break

            dynamic_round_info = round_info
            if breathing_hints:
                dynamic_round_info = f"{dynamic_round_info}\n\n{breathing_hints}"

            # 图谱驱动：个人化压力注入（替代战略家注入）
            if graph_policy and ctx.claim_graph:
                pressure_text = graph_policy.get_pressure_for_agent(ctx.claim_graph, speaker.agent_id)
            else:
                pressure_text = ""

            # 构建上下文（图谱驱动模式）
            agent_ctx = ctx.context_manager.build_context(
                speaker, ctx.memory, round_num, context_type="speak",
                claim_graph=ctx.claim_graph,
                focus_question=focus.focus_question_content if focus else "",
                pressure_text=pressure_text,
            )

            logger.info(f"[Round {round_num}] 开始发言: {speaker.name} (两阶段LLM调用)")
            if ctx.token_tracker:
                ctx.token_tracker.set_context(agent_id=speaker.agent_id, context_type="speak")
            t_speak = _time.time()
            try:
                # 对话位置（纯代码推导）
                rounds_since = self._get_rounds_since_spoke(ctx, speaker.agent_id)
                pos = compute_dialogue_position(
                    speaker.agent_id, speaker.name,
                    ctx.memory.stream.get_recent_messages(5),
                    rounds_since,
                )
                dialogue_pos = pos.value

                # 本轮核心问题（来自 GraphPolicy 而非 Strategist）
                current_q = focus.focus_question_content if focus else ""

                # speak() 内部两阶段
                output = speaker.speak(
                    agent_ctx, ctx.llm,
                    round_info=dynamic_round_info,
                    tools=ctx.tool_registry,
                    emit_event=ctx.emit_event,
                    discussion_intent="",
                    dialogue_position=dialogue_pos,
                    current_question=current_q,
                    phase_speech_type_guidance="",
                    claim_graph_summary="",  # 拓扑已通过 context 传入
                )
            finally:
                if ctx.token_tracker:
                    ctx.token_tracker.clear_context()
            logger.info(f"[Round {round_num}] {speaker.name} 发言完成: type={output.speech_type}, len={len(output.speech)}, 耗时{_time.time()-t_speak:.1f}s")

            # 叙事弧线：标记第一个非 Pass 发言
            if ctx.session_ctrl and output.speech_type != "Pass":
                ctx.session_ctrl.dimension.mark_first_speech()

            # ClaimGraph: 校验 + 记录（写前验证）
            if ctx.claim_graph is not None:
                try:
                    from src.core.claim_extractor import extract_claim_operation, build_claim_from_operation
                    from src.core.claim_validator import ClaimValidator
                    from src.core.epistemic_tagger import EpistemicTagger

                    op = extract_claim_operation(output, speaker.agent_id, round_num)
                    claim = build_claim_from_operation(op, speaker.agent_id, round_num)

                    # 设置 question_id（如果 Agent 声明了）
                    if hasattr(output, 'target_question_id') and output.target_question_id:
                        claim.question_id = output.target_question_id
                    elif focus and focus.focus_question_id:
                        claim.question_id = focus.focus_question_id

                    # 校验（旁观者模式：打标签但不阻断）
                    validator = ClaimValidator()
                    validation = validator.validate(op, ctx.claim_graph)
                    if validation.has_warnings:
                        validator.apply_to_claim(claim, validation)

                    # 认识论标记
                    tagger = EpistemicTagger()
                    tagger.tag(claim, ctx.claim_graph)

                    # 添加到图谱
                    ctx.claim_graph.add_claim(claim)

                    # 处理附带的 new_claims
                    for new_claim_detail in op.new_claims:
                        ctx.claim_graph.add_from_new_claim_detail(
                            detail=new_claim_detail,
                            author=speaker.agent_id,
                            round_num=round_num,
                            responds_to=claim.id,
                            operation=op.operation,
                        )
                except Exception as e:
                    logger.debug("ClaimGraph 记录失败（不影响讨论）: %s", e)

            # 读取工具调用历史
            tool_history = getattr(speaker, '_last_tool_history', [])
            # 构建策略 metadata
            strategy_meta = {}
            if dialogue_pos:
                strategy_meta["dialogue_position"] = dialogue_pos
            _process_speech(ctx, speaker, output, round_num, tool_history=tool_history, extra_metadata=strategy_meta)

            # 将发言映射到当前 episode
            if ctx.episode_tracker:
                current_ep = ctx.episode_tracker.get_current_episode()
                if current_ep:
                    msg_id = f"msg_{round_num:04d}_{speaker.agent_id}"
                    ctx.episode_tracker.map_speech(msg_id, current_ep.question_id)

            # 更新论证栈的 next_direction
            if output.next_direction:
                ctx.memory.update_from_speech(
                    agent_id=speaker.agent_id,
                    next_direction=output.next_direction,
                )

            # v2: 更新立场图谱 + 论证库存
            self._update_agent_memory_from_speech(ctx, speaker, output, round_num)

        # 记录员白板同步（每轮发言结束后触发）
        self._scribe_sync(ctx, round_num)

        # 记录员每轮结构化分析（Phase 1 依赖此数据）
        round_analysis = self._scribe_analyze(ctx, round_num)
        if round_analysis:
            ctx.last_round_analysis = round_analysis
            # 消费健康度指标：将 scribe 的信号转化为状态机动作
            if ctx.session_ctrl:
                ctx.session_ctrl.consume_health_signals(round_analysis)

    def _scribe_sync(self, ctx: ModeContext, round_num: int) -> None:
        """记录员白板同步。每轮发言结束后调用。"""
        if not ctx.scribe:
            return

        wb_config = ctx.config.memory.whiteboard
        whiteboard_chars = ctx.memory.whiteboard.total_chars()

        # 判断是否触发同步：周期触发 或 压缩触发
        interval_trigger = round_num > 0 and round_num % wb_config.auto_update_interval == 0
        compression_trigger = (
            wb_config.compression_threshold_chars > 0
            and whiteboard_chars > wb_config.compression_threshold_chars
        )

        if not (interval_trigger or compression_trigger):
            return

        trigger_reason = "interval" if interval_trigger else "compression"
        logger.info(f"[ScribeSync] 触发白板同步 (round {round_num}, 原因: {trigger_reason}, 白板字数: {whiteboard_chars})")

        try:
            # 调用方级重试：LLMClient 已有 HTTP 级重试，此处对关键路径增加
            # 操作级重试，避免单次 LLM 失败丢失整轮白板同步数据。
            sync_result = None
            max_caller_retries = 2
            for retry_attempt in range(max_caller_retries + 1):
                scribe_ctx = ctx.context_manager.build_context(ctx.scribe, ctx.memory, round_num, context_type="scribe")
                if ctx.token_tracker:
                    ctx.token_tracker.set_context(agent_id="scribe", context_type="scribe")
                try:
                    sync_result = ctx.scribe.sync_whiteboard(
                        scribe_ctx, ctx.llm,
                        whiteboard_chars=whiteboard_chars,
                        compression_threshold=wb_config.compression_threshold_chars,
                    )
                finally:
                    if ctx.token_tracker:
                        ctx.token_tracker.clear_context()

                if sync_result is not None:
                    break
                if retry_attempt < max_caller_retries:
                    logger.warning(
                        f"[ScribeSync] sync_whiteboard 返回 None (round {round_num}, "
                        f"caller retry {retry_attempt + 1}/{max_caller_retries})"
                    )

            if sync_result is None:
                logger.error(f"[ScribeSync] sync_whiteboard 在 {max_caller_retries + 1} 次尝试后仍返回 None (round {round_num})")
                self._write_scribe_log(ctx, round_num, "LLM调用失败（已重试）", [])
                return

            ops = sync_result.operations or []
            logger.info(f"[ScribeSync] LLM 返回 {len(ops)} 个操作 (round {round_num})")
            for i, op in enumerate(ops):
                logger.info(f"  [{i}] {op.action} → {op.section}: {op.content[:80]}...")

            # 质量门验证：白板操作 allowlist 检查
            if ctx.session_ctrl:
                ops = ctx.session_ctrl.quality_gate.validate_whiteboard_operations(ops)
                if len(ops) != len(sync_result.operations or []):
                    logger.info(f"[ScribeSync] 质量门过滤后剩余 {len(ops)} 个操作")

            # 写入会话日志
            self._write_scribe_log(ctx, round_num, "成功", ops)

            if ops:
                for op in ops:
                    ctx.memory.whiteboard.update(
                        section=op.section, action=op.action, content=op.content,
                        round_num=round_num, added_by="scribe",
                    )
                logger.info(f"[ScribeSync] 已应用 {len(ops)} 个白板操作 (round {round_num})")
            else:
                logger.info(f"[ScribeSync] 无操作需要应用 (round {round_num})")

        except Exception as e:
            logger.warning(f"[ScribeSync] 白板同步异常: {e}", exc_info=True)
            self._write_scribe_log(ctx, round_num, f"异常: {e}", [])

    def _scribe_analyze(self, ctx: ModeContext, round_num: int):
        """记录员每轮结构化分析。在白板同步之后运行。"""
        if not ctx.scribe:
            return None

        # 从 AgendaGraph 获取问题列表（替代已移除的 dimension_map）
        dim_labels = []
        if ctx.session_ctrl and ctx.session_ctrl.agenda_graph:
            dim_labels = ctx.session_ctrl.agenda_graph.get_all_questions()

        # 获取本轮锚定问题（从战略家输出）
        anchor_question = ""
        if ctx.last_strategy:
            anchor_question = getattr(ctx.last_strategy, 'anchor_question', None) or getattr(ctx.last_strategy, 'current_question', '')

        # 调用方级重试：避免单次 LLM 失败丢失整轮分析数据
        result = None
        max_caller_retries = 2
        for retry_attempt in range(max_caller_retries + 1):
            scribe_ctx = ctx.context_manager.build_context(
                ctx.scribe, ctx.memory, round_num, context_type="scribe"
            )
            if ctx.token_tracker:
                ctx.token_tracker.set_context(agent_id="scribe", context_type="scribe_analyze")
            try:
                result = ctx.scribe.analyze_round(
                    scribe_ctx, ctx.llm, dim_labels,
                    anchor_question=anchor_question,
                    language=ctx.config.discussion.language,
                )
            except Exception as e:
                logger.warning(f"[ScribeAnalyze] 分析失败 (round {round_num}, attempt {retry_attempt + 1}): {e}")
            finally:
                if ctx.token_tracker:
                    ctx.token_tracker.clear_context()

            if result is not None:
                break
            if retry_attempt < max_caller_retries:
                logger.warning(
                    f"[ScribeAnalyze] analyze_round 返回 None (round {round_num}, "
                    f"caller retry {retry_attempt + 1}/{max_caller_retries})"
                )

        if result:
            # 质量门验证：交叉检查 LLM 的锚点回应判断
            if result.anchor_coverage and ctx.session_ctrl:
                novelty = ctx.scheduling_state.get_latest_novelty() if ctx.scheduling_state else 0.5
                dim_round_count = ctx.session_ctrl.dimension.dim_round_count
                result.anchor_coverage = ctx.session_ctrl.quality_gate.validate_anchor_coverage(
                    result.anchor_coverage, novelty, dim_round_count
                )

            coverage_info = ""
            if result.anchor_coverage:
                ac = result.anchor_coverage
                coverage_info = f", anchor={'addressed' if ac.was_addressed else 'ignored'}({ac.quality})"
            logger.info(
                f"[ScribeAnalyze] Round {round_num}: "
                f"{len(result.arguments)} args, "
                f"{len(result.new_angles)} new angles, "
                f"{len(result.covered_dimensions)} dims covered{coverage_info}"
            )
        else:
            logger.error(f"[ScribeAnalyze] 分析在 {max_caller_retries + 1} 次尝试后仍失败 (round {round_num})")
        return result


    def _should_force_strategy(self, ctx: ModeContext) -> bool:
        """代码级强制触发判断——不依赖 LLM 布尔值。"""
        # 信号1：维度轮次接近上限（SessionController 驱动）
        if ctx.session_ctrl:
            dim_state = ctx.session_ctrl.dimension
            if dim_state.dim_round_count >= dim_state.max_rounds_per_dim - 1:
                logger.info(f"[Strategy] 强制触发：维度轮次 {dim_state.dim_round_count}/{dim_state.max_rounds_per_dim}")
                return True
            if dim_state.consecutive_low_coverage >= 1:
                logger.info(f"[Strategy] 强制触发：连续低覆盖 {dim_state.consecutive_low_coverage} 轮")
                return True

        # 信号2：新颖度分数持续走低
        if ctx.scheduling_state:
            novelty = ctx.scheduling_state.get_latest_novelty()
            if novelty < ctx.scheduling_state.novelty_low_threshold:
                logger.info(f"[Strategy] 强制触发：novelty={novelty:.2f} < {ctx.scheduling_state.novelty_low_threshold}")
                return True

        # 信号3（兼容旧逻辑）：记录员判断需要升级
        if ctx.last_round_analysis and ctx.last_round_analysis.anchor_coverage:
            if ctx.last_round_analysis.anchor_coverage.needs_escalation:
                logger.info("[Strategy] 强制触发：记录员判断 needs_escalation=True")
                return True

        return False

    def _strategist_decide(self, ctx: ModeContext, round_num: int):
        """战略家决策——在意图收集之前运行。"""
        if not ctx.strategist:
            return None

        # 维护近期 notice 去重队列
        if not hasattr(ctx, '_recent_notices'):
            ctx._recent_notices: list[str] = []

        # 注入当前维度 ID（由 SessionController 的 DimensionState 驱动）
        if ctx.current_directive and hasattr(ctx.strategist, 'set_current_dimension'):
            ctx.strategist.set_current_dimension(ctx.current_directive.dimension_id)

        strat_ctx = ctx.context_manager.build_context(
            ctx.strategist, ctx.memory, round_num, context_type="scribe"
        )

        analysis_text = self._format_round_analysis(ctx.last_round_analysis)

        # 获取上一轮锚定问题的回应检查
        last_anchor = ""
        last_coverage = None
        if ctx.last_strategy:
            last_anchor = getattr(ctx.last_strategy, 'anchor_question', None) or getattr(ctx.last_strategy, 'current_question', '')
        if ctx.last_round_analysis and ctx.last_round_analysis.anchor_coverage:
            last_coverage = ctx.last_round_analysis.anchor_coverage

        # 获取上一维度的讨论总结（维度切换过渡用）
        prev_dim_summary = ""
        should_elevate = False
        elevate_reason = ""
        if ctx.current_directive:
            prev_dim_summary = ctx.current_directive.previous_dimension_summary
            should_elevate = ctx.current_directive.should_elevate
            elevate_reason = ctx.current_directive.elevate_reason

        if ctx.token_tracker:
            ctx.token_tracker.set_context(agent_id="strategist", context_type="strategy")
        try:
            # v2: 如果有 AgendaGraph，使用 V2 决策
            agenda_graph = getattr(ctx.session_ctrl, 'agenda_graph', None) if ctx.session_ctrl else None
            if agenda_graph and hasattr(ctx.strategist, 'decide_strategy_v2'):
                # 获取罗盘历史
                compass_history = getattr(ctx, '_compass_history', None)
                # 获取叙事弧线 phase_hint
                arc_phase_hint = ""
                if ctx.current_directive:
                    arc_phase_hint = ctx.current_directive.arc_phase_hint

                result = ctx.strategist.decide_strategy_v2(
                    context=strat_ctx,
                    llm=ctx.llm,
                    round_analysis_text=analysis_text,
                    round_num=round_num,
                    total_rounds=ctx.config.discussion.max_rounds,
                    agenda_graph=agenda_graph,
                    last_anchor_question=last_anchor,
                    last_anchor_coverage=last_coverage,
                    language=ctx.config.discussion.language,
                    previous_dimension_summary=prev_dim_summary,
                    should_elevate=should_elevate,
                    elevate_reason=elevate_reason,
                    recent_notices=ctx._recent_notices,
                    coverage_ratio=ctx.scheduling_state.dimension_coverage_ratio if ctx.scheduling_state else 0.0,
                    compass_history=compass_history,
                    arc_phase_hint=arc_phase_hint,
                )
                # 处理议程图更新
                if result and result.agenda_updates and ctx.session_ctrl:
                    ctx.session_ctrl.apply_agenda_updates(result.agenda_updates)
                return result
            else:
                # v1: 使用原有决策
                return ctx.strategist.decide_strategy(
                    context=strat_ctx,
                    llm=ctx.llm,
                    round_analysis_text=analysis_text,
                    round_num=round_num,
                    total_rounds=ctx.config.discussion.max_rounds,
                    last_anchor_question=last_anchor,
                    last_anchor_coverage=last_coverage,
                    language=ctx.config.discussion.language,
                    previous_dimension_summary=prev_dim_summary,
                    should_elevate=should_elevate,
                    elevate_reason=elevate_reason,
                    recent_notices=ctx._recent_notices,
                    coverage_ratio=ctx.scheduling_state.dimension_coverage_ratio if ctx.scheduling_state else 0.0,
                )
        finally:
            if ctx.token_tracker:
                ctx.token_tracker.clear_context()

    def _format_round_analysis(self, analysis) -> str:
        """将 RoundAnalysis 格式化为战略家可读的文本。"""
        if not analysis:
            return "（尚无分析数据）"

        parts = []
        if analysis.arguments:
            parts.append("核心论点：")
            for arg in analysis.arguments:
                line = f"  - {arg.agent_id}: {arg.core_claim}"
                if arg.key_metaphor:
                    line += f" [比喻: {arg.key_metaphor}]"
                if arg.responds_to:
                    line += f" [回应: {arg.responds_to}]"
                parts.append(line)

        if analysis.new_angles:
            parts.append(f"新讨论角度：{', '.join(analysis.new_angles)}")

        if analysis.covered_dimensions:
            parts.append("触及的维度：")
            for dim in analysis.covered_dimensions:
                parts.append(f"  - {dim.id} ({dim.confidence}): {dim.evidence}")

        if analysis.convergence_hint:
            parts.append(f"收敛判断：{analysis.convergence_hint}")

        # 锚定问题回应检查（新增）
        if analysis.anchor_coverage:
            ac = analysis.anchor_coverage
            quality_map = {
                "deep": "深入回应", "surface": "表面回应",
                "token": "敷衍", "ignored": "完全没回应", "unknown": "未知",
            }
            parts.append(f"锚定问题回应：{quality_map.get(ac.quality, ac.quality)}")
            if ac.who_addressed:
                parts.append(f"  回应者：{', '.join(ac.who_addressed)}")
            if ac.evidence:
                parts.append(f"  证据：{ac.evidence[:100]}")

        return "\n".join(parts) if parts else "（无分析数据）"

    def _build_strategy_signal_summary(self, ctx: ModeContext) -> str:
        """为战略家构建信号摘要（含收敛信号）。"""
        parts = []

        # 从信号系统获取基础信号
        if ctx.signal_system:
            state = ctx.signal_system.get_state_summary()
            if state:
                parts.append(f"信号状态: {state}")

        return "\n".join(parts) if parts else "（无信号数据）"

    @staticmethod
    def _get_rounds_since_spoke(ctx: ModeContext, agent_id: str) -> int:
        """计算某个 agent 距离上次发言过了多少轮。"""
        recent = ctx.memory.stream.get_recent_messages(20)
        for i, msg in enumerate(reversed(recent)):
            if msg.agent_id == agent_id:
                # 用轮次差而不是消息索引
                if recent:
                    latest_round = recent[-1].round
                    return latest_round - msg.round
                return i
        return 20  # 从未发言过

    def _build_strategy_injection(self, ctx: ModeContext, agent_id: str) -> str:
        """构建策略注入文本，注入发言者的思考过程。"""
        strategy = ctx.last_strategy
        if not strategy:
            return ""

        # v2: 使用 thinking_hints + current_question + discussion_intent
        if hasattr(strategy, 'current_question'):
            parts = []
            parts.append(f"【当前讨论问题】{strategy.current_question}")
            if strategy.discussion_intent:
                parts.append(f"【讨论意图】{strategy.discussion_intent}")
            if strategy.thinking_hints:
                # 只注入通用提示（不包含其他角色名的提示对所有人有效）
                # 动态获取当前所有参与者的名字，用于过滤角色专属提示
                all_agent_names = [a.name for a in ctx.participants if a.agent_id != agent_id]
                current_agent = next((a for a in ctx.participants if a.agent_id == agent_id), None)
                current_name = current_agent.name if current_agent else ""
                relevant_hints = [
                    h for h in strategy.thinking_hints
                    if "所有人" in h
                    or current_name in h
                    or agent_id in h
                    or not any(name in h for name in all_agent_names)
                ]
                if relevant_hints:
                    parts.append("【你内心的提示】" + "\n".join(relevant_hints))
            injection = "\n".join(parts)
        else:
            # v1: 使用 current_question（cot_template 已废弃）
            parts = []
            q = getattr(strategy, 'current_question', None) or getattr(strategy, 'anchor_question', '')
            if q:
                parts.append(f"【当前讨论问题】{q}")
            injection = "\n".join(parts) if parts else ""

        # 如果是强制点名的 agent（preferred 但 energy=0）
        forced = getattr(ctx, '_forced_callouts', set())
        anchor_q = getattr(strategy, 'anchor_question', None) or getattr(strategy, 'current_question', '')
        if agent_id in forced and anchor_q:
            injection += (
                f"\n\n⚠️ 主持人直接向你提问：{anchor_q}\n"
                f"请你必须回应这个问题。即使你这一轮没有主动举手，"
                f"主持人认为你的视角对这个方向至关重要。"
            )

        return injection

    def _write_scribe_log(self, ctx: ModeContext, round_num: int, status: str, operations: list) -> None:
        """将记录员同步结果写入会话目录的日志文件。"""
        try:
            session_dir = ctx.session_manager.session_dir if ctx.session_manager else None
            if not session_dir:
                return
            log_path = session_dir / "scribe_sync.log"
            from datetime import datetime
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"\n{'='*60}\n")
                f.write(f"[{timestamp}] Round {round_num} | 状态: {status}\n")
                if operations:
                    for i, op in enumerate(operations):
                        f.write(f"  操作{i+1}: {op.action} → {op.section}\n")
                        f.write(f"    内容: {op.content}\n")
                else:
                    f.write("  操作: （无）\n")
                # 写入当前白板快照
                if ctx.memory:
                    f.write(f"\n--- 白板快照 (round {round_num}) ---\n")
                    for section, entries in ctx.memory.whiteboard.sections.items():
                        active = [e for e in entries if not e.cold]
                        if active:
                            f.write(f"\n## {section}\n")
                            for e in active:
                                f.write(f"  - [{e.round}] {e.content}\n")
                        else:
                            cold = [e for e in entries if e.cold]
                            f.write(f"\n## {section}\n")
                            if cold:
                                f.write(f"  （{len(cold)}条已归档）\n")
                            else:
                                f.write("  （空）\n")
        except Exception as e:
            logger.warning(f"[ScribeSync] 写入日志失败: {e}")
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().isoformat()


def _process_speech(ctx: ModeContext, agent: BaseAgent, output: SpeechOutput, round_num: int, tool_history: list | None = None, extra_metadata: dict | None = None) -> None:
    """将发言写入记忆和转录，打印到终端，推送 SSE 事件。"""
    metadata = {}
    if extra_metadata:
        metadata.update(extra_metadata)
    if tool_history:
        metadata["tool_calls"] = [
            {"tool": h["tool"], "input": h["input"], "output": h["output"]}
            for h in tool_history
        ]
    # Mode A 原生思维链（仅当 thought 为空时存入，避免覆盖 Mode B 的外部化思考）
    native_thinking = getattr(agent, '_last_thinking', '')
    if native_thinking and not output.thought:
        metadata["native_thinking"] = native_thinking
    # v2: 立场自声明存入 metadata（供记录员立场校验）
    if output.stance_update:
        metadata["stance_update"] = output.stance_update
    if output.speech_type == "Dissent" and output.target_claim:
        metadata["target_claim"] = output.target_claim
    message = Message(
        id=f"msg_{round_num:04d}_{agent.agent_id}",
        round=round_num,
        timestamp=_now_iso(),
        agent_id=agent.agent_id,
        agent_name=agent.name,
        agent_role=agent.role,
        content=output.speech,
        speech_type=output.speech_type,
        mentions=output.mentions,
        review=output.review,
        thought=output.thought,
        metadata=metadata,
    )
    ctx.memory.stream.add_message(message)
    ctx.transcript.write_message(message)

    # 注意：论证栈的更新由调用方负责（speaker_focus 在 Phase 3.5，next_direction 在 _serial_speak 中）

    role_tag = {"moderator": "Mod", "participant": "Agent", "scribe": "Scribe", "strategist": "Strat"}.get(agent.role, "Agent")
    print(f"\n[Round {round_num}] [{role_tag}] {agent.name}:")
    print(f"  {output.speech}")

    # 推送 SSE 事件到前端
    if ctx.emit_event:
        ctx.emit_event("message", message.to_dict())
        # 白板更新（非每条都推，由 scribe 定期同步时推送）
