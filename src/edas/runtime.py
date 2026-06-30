"""AgentRuntime — 把六大模块串起来的执行引擎。

每个 Agent 的一次发言，都走一遍 AgentRuntime 的标准流程：
1. ContextAssembler 组装个性化上下文
2. ActionSpace 过滤出合法动作列表
3. LLM 从合法动作中选择一个 + 填充参数
4. Event 生成 → append 到 EventStream
5. 所有 Projection 更新
6. Scheduler 计算下一位发言者
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import yaml

from edas.actions import ActionSpace
from edas.context.assembler import ContextAssembler
from edas.events import EventStream
from edas.projections.base import Projection
from edas.scheduler import PressureScheduler, RoundRobinScheduler, Scheduler, TerminationPolicy
from edas.types import Event, ModeState, estimate_tokens, generate_event_id, now_iso

logger = logging.getLogger(__name__)

_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)


class AgentRuntime:
    """EDAS 执行引擎。串联六大模块。"""

    def __init__(
        self,
        event_stream: EventStream,
        projections: dict[str, Projection],
        action_space: ActionSpace,
        scheduler: Scheduler,
        context_assembler: ContextAssembler,
        state_builder: 'StateBuilder',
        llm_client: Any = None,
        token_budget: int = 8000,
        snapshot_interval: int = 20,
    ) -> None:
        self.event_stream = event_stream
        self.projections = projections
        self.action_space = action_space
        self.scheduler = scheduler
        self.context_assembler = context_assembler
        self.state_builder = state_builder
        self.llm = llm_client
        self.token_budget = token_budget
        self.snapshot_interval = snapshot_interval

        self.round: int = 0
        self._transcript: list[Event] = []

        # 注册 Projection 到 EventStream
        for proj in self.projections.values():
            self.event_stream.subscribe(proj)

    @classmethod
    def from_config(cls, config_path: str, llm_client: Any = None) -> 'AgentRuntime':
        """从 YAML 配置创建 Runtime。"""
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)

        from edas.modes.salon import create_salon_action_space
        from edas.projections.claim_graph import ClaimGraphProjection
        from edas.projections.memory import MemoryProjection
        from edas.context.salon_providers import (
            MemoryProvider,
            PressureProvider,
            SoulProvider,
            SystemRuleProvider,
            TopologyProvider,
        )

        # 创建组件
        event_stream = EventStream()

        # Projections
        cg_proj = ClaimGraphProjection()
        mem_proj = MemoryProjection()
        projections = {
            "claim_graph": cg_proj,
            "memory": mem_proj,
        }

        # ActionSpace
        action_space = create_salon_action_space()

        # Scheduler
        term_config = config.get("termination", {})
        termination = TerminationPolicy(term_config)
        scheduler = PressureScheduler(termination=termination)

        # ContextAssembler
        assembler = ContextAssembler()
        assembler.register(SystemRuleProvider())
        assembler.register(TopologyProvider())
        assembler.register(PressureProvider())
        assembler.register(MemoryProvider())

        # StateBuilder
        state_builder = StateBuilder(projections)

        return cls(
            event_stream=event_stream,
            projections=projections,
            action_space=action_space,
            scheduler=scheduler,
            context_assembler=assembler,
            state_builder=state_builder,
            llm_client=llm_client,
            token_budget=8000,
        )

    def run(self, topic: str, agents: list[str]) -> 'RunResult':
        """主循环。同步版本。"""
        logger.info(f"开始讨论: {topic}, 参与者: {agents}")

        # 注入话题事件
        self.event_stream.append(Event(
            type="session_start",
            payload={"topic": topic, "agents": agents},
            visible_to=["*"],
        ))

        result = RunResult(topic=topic, agents=agents)

        while self.scheduler.should_continue(self.round, self.projections):
            self.round += 1
            logger.info(f"=== 第 {self.round} 轮 ===")

            # 构建状态快照
            state = self.state_builder.build()

            # 计算优先级
            priority = self.scheduler.compute_priority(agents, state, self.projections)
            logger.info(f"发言顺序: {priority.ranked_ids}")

            # 按优先级执行 Agent
            round_events = []
            for agent_id in priority.ranked_ids:
                event = self._execute_agent(agent_id, state)
                if event:
                    round_events.append(event)
                    self._transcript.append(event)

            # 轮次结束事件
            round_end = Event(
                type="round_end",
                round=self.round,
                visible_to=["*"],
            )
            self.event_stream.append(round_end)
            round_events.append(round_end)

            result.rounds.append({
                "round": self.round,
                "events": round_events,
                "speaker_order": priority.ranked_ids,
            })

            # Snapshot 检查
            if self.round % self.snapshot_interval == 0:
                self._save_snapshots()

        # 会话结束
        self.event_stream.append(Event(
            type="session_end",
            payload={"total_rounds": self.round},
            visible_to=["*"],
        ))

        result.total_rounds = self.round
        result.transcript = self._transcript
        logger.info(f"讨论结束，共 {self.round} 轮")
        return result

    def _execute_agent(self, agent_id: str, state: ModeState) -> Event | None:
        """执行单个 Agent 的一次发言。"""
        # 1. 上下文组装
        context = self.context_assembler.assemble(agent_id, state, self.token_budget)

        # 2. 合法动作过滤
        available = self.action_space.get_available(agent_id, state)
        if not available:
            logger.warning(f"Agent {agent_id} 无合法动作，跳过")
            self.event_stream.append(Event(
                type="agent_skip",
                agent_id=agent_id,
                round=self.round,
                payload={"reason": "no_valid_actions"},
                visible_to=["*"],
            ))
            return None

        # 3. 生成 LLM schema
        schema = self.action_space.to_llm_schema(available, state)

        # 4. LLM 选择动作
        try:
            action_result = self._call_llm(context, schema, available)
        except Exception as e:
            logger.error(f"Agent {agent_id} LLM 调用失败: {e}")
            self.event_stream.append(Event(
                type="agent_timeout",
                agent_id=agent_id,
                round=self.round,
                payload={"reason": str(e)},
                visible_to=["*"],
            ))
            return None

        # 5. 生成事件
        event = Event(
            id=generate_event_id(),
            round=self.round,
            agent_id=agent_id,
            type="speech",
            payload=action_result,
            visible_to=["*"],
            timestamp=now_iso(),
        )
        self.event_stream.append(event)
        return event

    def _call_llm(self, context: str, schema: dict, available: list) -> dict:
        """调用 LLM 选择动作。"""
        if self.llm is None:
            # 无 LLM 时返回第一个可用动作
            action = available[0]
            return {"action": action.type, "content": f"[模拟] {action.description}"}

        # 构建 prompt
        action_list = "\n".join(
            f"- {a.type}: {a.description}" for a in available
        )
        prompt = f"""{context}

## 可用动作
从以下动作中选择一个执行：
{action_list}

请以 JSON 格式返回你的选择：
{{"action": "动作类型", "content": "你的发言内容", "target_claim_id": "目标论点ID（如果需要）", "evidence": ["论据"]}}"""

        messages = [{"role": "user", "content": prompt}]

        # 使用 chat() 而非 chat_structured()，因为我们注入了 JSON schema
        raw = self.llm.chat(messages)

        # 解析 JSON
        try:
            # 尝试从响应中提取 JSON
            result = self._extract_json(raw)
            if result and "action" in result:
                return result
        except Exception:
            pass

        # 解析失败，用第一个可用动作兜底
        logger.warning(f"LLM 输出解析失败，使用兜底动作: {raw[:200]}")
        return {"action": available[0].type, "content": raw}

    def _extract_json(self, text: str) -> dict | None:
        """从 LLM 输出中提取 JSON。"""
        # 尝试直接解析
        text = text.strip()
        if text.startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass

        # 尝试找 JSON 块
        import re
        json_match = re.search(r'\{[^{}]*"action"[^{}]*\}', text, re.DOTALL)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass

        return None

    def _save_snapshots(self) -> None:
        """保存所有 Projection 的快照。"""
        last_id = self.event_stream.get_last_event_id() or ""
        for name, proj in self.projections.items():
            state = proj.save_snapshot()
            self.event_stream.save_snapshot(
                projection_id=name,
                state=state,
                round=self.round,
                event_id=last_id,
            )
        logger.info(f"已保存第 {self.round} 轮快照")


class StateBuilder:
    """从 Projections 聚合 ModeState。"""

    def __init__(self, projections: dict[str, Projection]) -> None:
        self.projections = projections

    def build(self) -> ModeState:
        """从所有 Projection 的 get_state() 聚合为 ModeState。"""
        from edas.modes.salon import SalonState
        from edas.projections.claim_graph import ClaimGraphState
        from edas.projections.memory import MemoryState

        cg_state = self.projections["claim_graph"].get_state() if "claim_graph" in self.projections else ClaimGraphState(nodes=[])
        mem_state = self.projections["memory"].get_state() if "memory" in self.projections else MemoryState()

        return SalonState(
            claim_graph=cg_state,
            memory=mem_state,
        )


class RunResult:
    """运行结果。"""

    def __init__(self, topic: str = "", agents: list[str] | None = None):
        self.topic = topic
        self.agents = agents or []
        self.total_rounds: int = 0
        self.rounds: list[dict] = []
        self.transcript: list[Event] = []
