# EDAS v2 分阶段实施计划

> 基于 `edas-v2-design.md` (v2.1) + `edas-v2-review-fixes.md` 补丁

版本：v1.0
日期：2026-06-22

---

## 一、依赖图与并行分析

```
Layer 0  ┌─────────────────────────────────────────────┐
(基础)   │  edas/types.py          edas/events.py      │  ← 无项目依赖，可最先并行
         │  (Event, ActionDef等)    (EventStream)       │
         └──────────────┬──────────────────────────────┘
                        │
Layer 1  ┌──────────────▼──────────────────────────────┐
(纯数据) │  edas/projections/base.py                    │  ← 依赖 Layer 0
         │  (Projection ABC, ModeState)                 │
         └──────────────┬──────────────────────────────┘
                        │
         ┌──────────────┼──────────────────────────────┐
         │              │                              │
Layer 2  ▼              ▼                              ▼
(可并行) edas/projections/    edas/actions.py       edas/scheduler.py
         claim_graph.py       (ActionSpace,         (Scheduler ABC,
         (ClaimGraphProjection PreconditionRegistry,  PressureScheduler,
         包装现有ClaimGraph)   RuleEngine)            TerminationPolicy)
              │                     │                     │
         ┌────┘                     │                     │
         ▼                          ▼                     │
Layer 3  edas/context/              │                     │
(可并行) (ContextAssembler,         │                     │
         Provider注册表,            │                     │
         salon_providers.py)        │                     │
              │                     │                     │
              └─────────┬───────────┘─────────────────────┘
                        │
Layer 4  ┌──────────────▼──────────────────────────────┐
(集成)   │  edas/runtime.py (AgentRuntime)              │
         │  edas/modes/salon.py + config/modes/salon.yaml│
         └──────────────┬──────────────────────────────┘
                        │
Layer 5  ┌──────────────▼──────────────────────────────┐
(胶水)   │  edas/bridge.py (与现有Orchestrator桥接)     │
         │  edas/modes/{interview,debate,...}.py 占位    │
         └─────────────────────────────────────────────┘
```

**可并行的模块组**：

| 并行组 | 模块 | 互相依赖 |
|--------|------|---------|
| **A**（Day 1-2） | types.py ↔ events.py ↔ projections/base.py | 无，可独立开发 |
| **B**（Day 3-4） | projections/claim_graph.py ↔ actions.py ↔ scheduler.py ↔ context/ | 无跨模块依赖，共享 types.py |
| **C**（Day 3-4） | context/salon_providers.py 内部各 Provider | 无互相依赖 |

---

## 二、Phase 0：抽象接口定义（2-3 天）

**目标**：定义所有基类和类型，不改现有代码。

### 2.1 `src/edas/types.py`（并行组 A）

所有数据类型定义，零外部依赖。

```python
# 核心类型
class Event(BaseModel):
    id: str
    round: int
    agent_id: str
    type: str
    payload: dict
    visible_to: list[str]
    timestamp: str
    schema_version: int = 1

class EventFilter(BaseModel):
    types: list[str] | None = None
    agent_id: str | None = None
    after_round: int | None = None
    after_event_id: str | None = None

@dataclass
class Snapshot:
    projection_id: str
    state: dict
    round: int
    event_id: str
    timestamp: str

class ActionDef(BaseModel):
    type: str
    description: str
    params_schema: dict
    preconditions: list[dict]  # [{"check_name": "xxx", "reason": "xxx"}]

@dataclass
class Precondition:
    check_name: str   # 注册表名称
    reason: str

class ModeState(BaseModel):
    """所有模式状态聚合的基类。frozen 保证只读。"""
    class Config:
        frozen = True

@dataclass
class PriorityResult:
    ranked_ids: list[str]
    scores: dict[str, float]
    skip_ids: list[str]
```

**测试**：`tests/edas/test_types.py`

```python
class TestEvent:
    def test_create(self): ...
    def test_serialization_roundtrip(self): ...
    def test_schema_version_default(self): ...

class TestModeState:
    def test_frozen_rejects_mutation(self): ...
    def test_subclass_fields_accessible(self): ...

class TestActionDef:
    def test_create_with_preconditions(self): ...
```

---

### 2.2 `src/edas/events.py`（并行组 A）

EventStream 实现。依赖 types.py。

```python
class EventStream:
    def __init__(self):
        self._events: list[Event] = []
        self._subscribers: list[Projection] = []
        self._snapshots: dict[str, Snapshot] = {}

    def append(self, event: Event) -> None:
        """追加事件，通知所有 Projection。"""
        self._events.append(event)
        for proj in self._subscribers:
            proj.on_event(event)

    def subscribe(self, projection: 'Projection') -> None:
        self._subscribers.append(projection)

    def query(self, filter: EventFilter | None = None) -> list[Event]:
        """按条件查询历史事件。"""
        ...

    def save_snapshot(self, projection_id: str, state: dict,
                      round: int, event_id: str) -> None: ...
    def load_snapshot(self, projection_id: str) -> Snapshot | None: ...
```

**测试**：`tests/edas/test_events.py`

```python
def test_append_and_query():
    """追加事件后可查询到。"""
    stream = EventStream()
    event = Event(id="e1", round=1, agent_id="A", type="speech",
                  payload={}, visible_to=["*"], timestamp="2026-01-01T00:00:00")
    stream.append(event)
    assert len(stream.query()) == 1

def test_subscribe_notified():
    """订阅的 Projection 收到新事件通知。"""
    stream = EventStream()
    proj = MockProjection()
    stream.subscribe(proj)
    stream.append(some_event)
    proj.on_event.assert_called_once_with(some_event)

def test_snapshot_save_and_load():
    """快照保存/加载往返一致。"""
    stream = EventStream()
    stream.save_snapshot("test_proj", {"data": 1}, round=5, event_id="e5")
    snap = stream.load_snapshot("test_proj")
    assert snap.state == {"data": 1}
    assert snap.round == 5

def test_query_filter_by_type():
    """按类型过滤事件。"""
    ...
```

---

### 2.3 `src/edas/projections/base.py`（并行组 A）

Projection ABC + ReplayGuard。

```python
class Projection(ABC):
    projection_id: str

    def __init__(self):
        self._replay_mode = False

    @abstractmethod
    def _process_event(self, event: Event) -> None:
        """核心状态更新，始终执行。"""

    def _on_event_side_effect(self, event: Event) -> None:
        """副作用钩子，回放时自动跳过。"""
        pass

    def on_event(self, event: Event) -> None:
        self._process_event(event)
        if not self._replay_mode:
            self._on_event_side_effect(event)

    @abstractmethod
    def get_state(self) -> ModeState: ...

    @abstractmethod
    def reset(self) -> None: ...

    def save_snapshot(self) -> dict:
        return self.get_state().model_dump()

    def load_snapshot(self, data: dict) -> None:
        ...

    @contextmanager
    def replay_guard(self):
        old = self._replay_mode
        self._replay_mode = True
        try:
            yield
        finally:
            self._replay_mode = old
```

**测试**：`tests/edas/test_projection_base.py`

```python
class ConcreteProjection(Projection):
    """测试用具象子类。"""
    projection_id = "test"
    def __init__(self):
        super().__init__()
        self.events_processed = []
        self.side_effects = []

    def _process_event(self, event):
        self.events_processed.append(event)

    def _on_event_side_effect(self, event):
        self.side_effects.append(event)

    def get_state(self): return {"processed": len(self.events_processed)}
    def reset(self): self.events_processed.clear(); self.side_effects.clear()

def test_process_event_always_called():
    proj = ConcreteProjection()
    proj.on_event(e1)
    assert e1 in proj.events_processed

def test_side_effect_skipped_during_replay():
    proj = ConcreteProjection()
    with proj.replay_guard():
        proj.on_event(e1)
    assert e1 in proj.events_processed
    assert e1 not in proj.side_effects

def test_side_effect_called_outside_replay():
    proj = ConcreteProjection()
    proj.on_event(e1)
    assert e1 in proj.side_effects
```

---

### 2.4 `src/edas/actions.py`（并行组 B）

ActionSpace + PreconditionRegistry + RuleEngine。

```python
class PreconditionRegistry:
    _checks: dict[str, Callable[[str, ModeState], bool]] = {}

    @classmethod
    def register(cls, name: str):
        def decorator(fn):
            cls._checks[name] = fn
            return fn
        return decorator

    @classmethod
    def get(cls, name: str) -> Callable:
        return cls._checks[name]

class Rule(ABC):
    @abstractmethod
    def blocks(self, action: ActionDef, agent_id: str, state: ModeState) -> bool: ...
    @abstractmethod
    def reason(self) -> str: ...

class RuleEngine:
    def __init__(self, rules: list[Rule]):
        self.rules = rules

    def get_blocked_actions(self, agent_id, state, all_actions) -> set[str]:
        blocked = set()
        for action in all_actions:
            for rule in self.rules:
                if rule.blocks(action, agent_id, state):
                    blocked.add(action.type)
                    break
        return blocked

class ActionSpace:
    def __init__(self, actions: list[ActionDef], rules: list[Rule]):
        self.actions = actions
        self.rule_engine = RuleEngine(rules)

    def get_available(self, agent_id: str, state: ModeState) -> list[ActionDef]:
        blocked = self.rule_engine.get_blocked_actions(agent_id, state, self.actions)
        available = []
        for action in self.actions:
            if action.type in blocked:
                continue
            ok, _ = action.check_preconditions(agent_id, state)
            if ok:
                available.append(action)
        # idle 始终可用
        if not any(a.type == "idle" for a in available):
            available.append(IDLE_ACTION)
        return available

    def to_llm_schema(self, available: list[ActionDef]) -> dict:
        """生成 Function Calling JSON Schema。"""
        ...
```

**测试**：`tests/edas/test_actions.py`

```python
def test_precondition_registry():
    @PreconditionRegistry.register("alive")
    def check_alive(aid, state): return True
    assert PreconditionRegistry.get("alive") is not None

def test_get_available_filters_by_precondition():
    @PreconditionRegistry.register("alive")
    def check_alive(aid, state): return state.characters[aid].alive

    action = ActionDef(type="search", ..., preconditions=[{"check_name": "alive", ...}])
    space = ActionSpace([action], rules=[])
    state = ModeState(characters={"A": {"alive": False}})
    available = space.get_available("A", state)
    assert not any(a.type == "search" for a in available)

def test_idle_always_available():
    space = ActionSpace([], rules=[])
    available = space.get_available("A", some_state)
    assert any(a.type == "idle" for a in available)

def test_to_llm_schema_valid():
    schema = space.to_llm_schema(available)
    jsonschema.Draft7Validator.check_schema(schema)
```

---

### 2.5 `src/edas/scheduler.py`（并行组 B）

```python
class TerminationPolicy:
    def __init__(self, config: dict):
        self.min_rounds = config.get("min_rounds", 0)
        self.max_rounds = config.get("max_rounds", float("inf"))
        self.novelty_threshold = config.get("novelty_threshold", None)
        self.coverage_threshold = config.get("coverage_threshold", None)

    def should_continue(self, round: int, projections: dict) -> tuple[bool, str]:
        if round >= self.max_rounds:
            return False, f"达到最大轮次 {self.max_rounds}"
        if round < self.min_rounds:
            return True, f"未达到最小轮次 {self.min_rounds}"
        # ... novelty/coverage checks
        return True, "继续讨论"

class Scheduler(ABC):
    def __init__(self, termination: TerminationPolicy):
        self.termination = termination

    @abstractmethod
    def compute_priority(self, agents, state, projections) -> PriorityResult: ...

    def should_continue(self, round, projections) -> bool:
        cont, _ = self.termination.should_continue(round, projections)
        return cont

class PressureScheduler(Scheduler):
    """从现有 GraphPolicy.compute_speaker_priority() 迁移。"""
    SILENCE_WEIGHT = 35.0
    CLAIM_RESPONSE_WEIGHT = 30.0
    ...

    def compute_priority(self, agents, state, projections) -> PriorityResult:
        # 迁移自 GraphPolicy 的评分逻辑
        ...
```

**测试**：`tests/edas/test_scheduler.py`

```python
def test_termination_max_rounds():
    policy = TerminationPolicy({"max_rounds": 10})
    assert policy.should_continue(10, {})[0] == False

def test_termination_novelty():
    policy = TerminationPolicy({"novelty_threshold": 0.2})
    # mock projection with low novelty
    ...

def test_pressure_scheduler_silence_priority():
    """沉默最久的 Agent 优先级最高。"""
    scheduler = PressureScheduler(TerminationPolicy({}))
    # mock agents with different silence durations
    result = scheduler.compute_priority(agents, state, projections)
    assert result.ranked_ids[0] == "most_silent_agent"
```

---

### 2.6 `src/edas/context/assembler.py` + `provider.py`（并行组 B）

```python
class ContextProvider(ABC):
    priority: int = 0

    @abstractmethod
    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        ...

class ContextAssembler:
    def __init__(self):
        self.providers: list[ContextProvider] = []

    def register(self, provider: ContextProvider):
        self.providers.append(provider)
        self.providers.sort(key=lambda p: p.priority)

    def assemble(self, agent_id: str, state: ModeState, token_budget: int) -> str:
        # 按优先级分配 token 预算
        total_priority = sum(p.priority + 1 for p in self.providers)
        sections = []
        for provider in self.providers:
            share = int(token_budget * (provider.priority + 1) / total_priority)
            text = provider.inject(agent_id, state, share)
            if text:
                sections.append(text)
        return "\n\n".join(sections)
```

**测试**：`tests/edas/test_context_assembler.py`

```python
def test_providers_sorted_by_priority():
    asm = ContextAssembler()
    asm.register(MockProvider(priority=30))
    asm.register(MockProvider(priority=10))
    assert asm.providers[0].priority == 10

def test_provider_returning_none_skipped():
    asm = ContextAssembler()
    asm.register(MockProvider(priority=10, returns=None))
    asm.register(MockProvider(priority=20, returns="hello"))
    result = asm.assemble("A", state, 1000)
    assert "hello" in result

def test_token_budget_respected():
    """Provider 收到的 max_tokens 不超过其份额。"""
    ...
```

---

## 三、Phase 1：Salon 模式迁移（3-4 天）

**目标**：ClaimGraphProjection 包装现有 ClaimGraph，Salon 模式跑通。

### 3.1 `src/edas/projections/claim_graph.py`

**这是迁移的关键验证点。**

```python
class ClaimGraphState(ModeState):
    nodes: list[dict]
    edges: list[dict]
    focus_question: str | None
    novelty_score: float
    unresponded_pressure: dict[str, list[str]]  # agent_id -> [claim_ids]

class ClaimGraphProjection(Projection):
    projection_id = "claim_graph"

    def __init__(self, legacy_graph: ClaimGraph | None = None):
        super().__init__()
        self._graph = legacy_graph or ClaimGraph()

    def _process_event(self, event: Event):
        if event.type == "speech":
            self._handle_speech_event(event)
        elif event.type == "round_end":
            self._graph.advance_all_survival()

    def _handle_speech_event(self, event: Event):
        payload = event.payload
        if "operation" in payload and payload["operation"]:
            detail = NewClaimDetail(
                content=payload.get("content", ""),
                operation=payload["operation"],
                responds_to=payload.get("responds_to"),
            )
            self._graph.add_from_new_claim_detail(
                detail=detail,
                author=event.agent_id,
                round_num=event.round,
            )

    def get_state(self) -> ClaimGraphState:
        return ClaimGraphState(
            nodes=self._extract_nodes(),
            edges=self._extract_edges(),
            focus_question=self._get_focus_question_text(),
            novelty_score=self._graph.compute_novelty(),
            unresponded_pressure=self._extract_pressure(),
        )

    def reset(self):
        self._graph = ClaimGraph()
```

**关键测试**：`tests/edas/test_claim_graph_projection.py`

```python
def test_regression_lifecycle():
    """相同操作序列 → 状态与直接操作 ClaimGraph 一致。"""
    old_graph = ClaimGraph()
    new_proj = ClaimGraphProjection()

    events = [
        make_speech_event("A", operation="thesis", content="自由意志存在"),
        make_speech_event("B", operation="rebuttal", content="决定论反驳", responds_to="c1"),
        make_speech_event("A", operation="concession", content="承认", responds_to="c2"),
    ]

    for e in events:
        # 旧系统
        old_graph.add_from_new_claim_detail(...)
        # 新系统
        new_proj.on_event(e)

    old_state = old_graph.to_dict()
    new_state = new_proj.get_state()
    assert new_state.nodes == old_state["claims"]
    # ... 更多断言

def test_regression_from_existing_tests():
    """复用 tests/test_integration.py 的测试数据。"""
    # 读取现有测试的 fixture，通过 Projection 运行，验证结果一致
    ...

def test_replay_guard_skips_advance():
    """回放时 advance_all_survival 不被触发。"""
    proj = ClaimGraphProjection()
    with proj.replay_guard():
        proj.on_event(round_end_event)
    # 验证 survival 未推进
```

---

### 3.2 `src/edas/projections/memory.py`

```python
class MemoryState(ModeState):
    recent_messages: list[dict]
    summaries: list[dict]
    whiteboard_brief: str
    agent_stacks: dict[str, dict]

class MemoryProjection(Projection):
    projection_id = "memory"

    def __init__(self, stream: ConversationStream, whiteboard: SharedWhiteboard):
        super().__init__()
        self._stream = stream
        self._whiteboard = whiteboard

    def _process_event(self, event: Event):
        if event.type == "speech":
            msg = Message(
                agent_id=event.agent_id,
                content=event.payload.get("content", ""),
                round=event.round,
            )
            self._stream.add_message(msg)

    def get_state(self) -> MemoryState:
        return MemoryState(
            recent_messages=[m.to_dict() for m in self._stream.get_recent(12)],
            summaries=[s.to_dict() for s in self._stream.get_summaries()],
            whiteboard_brief=self._whiteboard.get_brief(),
            agent_stacks={},
        )
```

**测试**：`tests/edas/test_memory_projection.py`

```python
def test_messages_accumulate():
    proj = MemoryProjection(ConversationStream(), SharedWhiteboard())
    proj.on_event(speech_event("A", "hello"))
    proj.on_event(speech_event("B", "world"))
    state = proj.get_state()
    assert len(state.recent_messages) == 2

def test_sliding_window():
    """超过 12 条消息后，旧消息被摘要。"""
    ...
```

---

### 3.3 `src/edas/context/salon_providers.py`

从现有 ContextManager 和 ClaimInjectionRouter 提取 Provider。

```python
class SystemRuleProvider(ContextProvider):
    priority = 0
    def inject(self, agent_id, state, max_tokens):
        # 从 config/souls 的系统规则注入
        ...

class SoulProvider(ContextProvider):
    priority = 10
    def __init__(self, agents: dict[str, BaseAgent]):
        self.agents = agents
    def inject(self, agent_id, state, max_tokens):
        agent = self.agents[agent_id]
        text = agent.get_system_prompt()
        return truncate(text, max_tokens)

class TopologyProvider(ContextProvider):
    priority = 20
    def inject(self, agent_id, state, max_tokens):
        graph_state = state.claim_graph  # 类型化访问
        # 三级降级
        full = self._format_full(graph_state)
        if estimate_tokens(full) <= max_tokens:
            return full
        local = self._format_local(graph_state, agent_id)
        if estimate_tokens(local) <= max_tokens:
            return local
        ids = self._format_ids(graph_state)
        return ids if estimate_tokens(ids) <= max_tokens else None

class PressureProvider(ContextProvider):
    priority = 30
    def inject(self, agent_id, state, max_tokens):
        pressure = state.claim_graph.unresponded_pressure.get(agent_id, [])
        if not pressure:
            return None
        return self._format_pressure(pressure, max_tokens)

class MemoryProvider(ContextProvider):
    priority = 40
    def inject(self, agent_id, state, max_tokens):
        # 从 MemoryState 注入三层记忆
        ...
```

**测试**：`tests/edas/test_salon_providers.py`

```python
def test_topology_provider_full():
    provider = TopologyProvider()
    state = make_salon_state(claim_graph=make_claim_graph_state(nodes=5))
    result = provider.inject("A", state, max_tokens=5000)
    assert "论点" in result  # 包含拓扑信息

def test_topology_provider_degrades():
    """token 预算不足时降级。"""
    provider = TopologyProvider()
    state = make_salon_state(claim_graph=make_claim_graph_state(nodes=50))
    result = provider.inject("A", state, max_tokens=100)
    # 应返回精简版本或 ID 列表
    assert result is None or len(result) < 200

def test_pressure_provider_only_own():
    """只返回当前 Agent 的未回应挑战。"""
    provider = PressureProvider()
    state = make_salon_state(pressure={"A": ["c1"], "B": ["c2"]})
    result = provider.inject("A", state, 500)
    assert "c1" in (result or "")
    assert "c2" not in (result or "")
```

---

### 3.4 `src/edas/modes/salon.py` + `config/modes/salon.yaml`

```python
class SalonState(ModeState):
    claim_graph: ClaimGraphState
    memory: MemoryState

# Salon 动作定义
SALON_ACTIONS = [
    ActionDef(type="propose_thesis", description="提出明确立场", ...),
    ActionDef(type="rebuttal", description="反驳他人论点", ...),
    ActionDef(type="extend", description="在他人基础上推进", ...),
    ActionDef(type="concede", description="承认对方有理", ...),
    ActionDef(type="ignore", description="本轮不参与该话题", ...),
    ActionDef(type="idle", description="完全不发言", ...),
]

# Salon 规则
class SilenceRule(Rule):
    """沉默 ≥3 轮的 Agent 强制只能 speak 或 idle。"""
    def blocks(self, action, agent_id, state):
        if action.type in ("propose_thesis", "rebuttal", "extend", "concede"):
            return False  # 这些动作不受限制
        return False  # 由 Scheduler 处理沉默，不在 Rule 层拦截

    def reason(self):
        return "沉默保护"
```

```yaml
# config/modes/salon.yaml
mode: salon
state_class: SalonState

actions:
  - propose_thesis
  - rebuttal
  - extend
  - concede
  - ignore
  - idle

rules:
  - silence_rule

projections:
  claim_graph: ClaimGraphProjection
  memory: MemoryProjection

scheduler: pressure_scheduler

context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topology, priority: 20}
  - {provider: pressure, priority: 30}
  - {provider: memory, priority: 40}

termination:
  min_rounds: 10
  max_rounds: 50
  novelty_threshold: 0.2
```

**测试**：`tests/edas/test_salon_mode.py`

```python
def test_salon_state_aggregation():
    """SalonState 正确聚合 ClaimGraphState + MemoryState。"""
    ...

def test_yaml_loads_correctly():
    """salon.yaml 加载后组件正确实例化。"""
    ...
```

---

### 3.5 `src/edas/runtime.py`

AgentRuntime 主循环。

```python
class AgentRuntime:
    def __init__(self, config_path: str):
        # 加载 YAML
        # 实例化组件

    async def run(self, topic: str, agents: list[str]):
        self._init_session(topic, agents)
        state = self.state_builder.build()

        while self.scheduler.should_continue(self.round, self.projections):
            priority = self.scheduler.compute_priority(agents, state, self.projections)
            for agent_id in priority.ranked_ids:
                await self.execute(agent_id, state)
            # 轮次结束
            self.event_stream.append(round_end_event())
            self._check_snapshot()
            self.round += 1
            state = self.state_builder.build()

    async def execute(self, agent_id: str, state: ModeState):
        # 1. 上下文组装
        context = self.context_assembler.assemble(agent_id, state, self.token_budget)

        # 2. 合法动作过滤
        available = self.action_space.get_available(agent_id, state)
        schema = self.action_space.to_llm_schema(available)

        # 3. LLM 选择动作
        action = await self.llm.function_call(context, schema)

        # 4. 生成事件
        event = Event(
            id=generate_id(),
            round=self.round,
            agent_id=agent_id,
            type="action",
            payload=action,
            visible_to=resolve_visibility(...),
            timestamp=now(),
        )
        self.event_stream.append(event)
```

**测试**：`tests/edas/test_runtime.py`

```python
@pytest.mark.asyncio
async def test_full_round():
    """Mock LLM → 完整一轮 → EventStream 有正确事件。"""
    runtime = build_test_runtime()
    runtime.llm = MockLLM(responses=[...])
    await runtime.run("测试话题", ["A", "B"])
    events = runtime.event_stream.query()
    assert any(e.type == "speech" for e in events)

@pytest.mark.asyncio
async def test_projection_state_updates():
    """一轮后 ClaimGraphProjection 状态正确更新。"""
    ...
```

---

## 四、Phase 2：桥接 + 回归（2 天）

### 4.1 `src/edas/bridge.py`

```python
class EdasOrchestratorBridge:
    """桥接现有 Orchestrator 和 EDAS AgentRuntime。

    python -m src.main --use-edas --mode salon → 走 EDAS
    python -m src.main --mode salon → 走旧路径（默认）
    """

    def __init__(self, config: SalonConfig):
        self.config = config

    def run(self, topic, agents, mode="salon", use_edas=False):
        if use_edas and mode == "salon":
            runtime = AgentRuntime.from_salon_config(self.config)
            asyncio.run(runtime.run(topic, agents))
        else:
            orchestrator = Orchestrator(self.config)
            orchestrator.run(topic, agents, mode)
```

### 4.2 `src/main.py` 修改

```python
# 新增命令行参数
parser.add_argument("--use-edas", action="store_true", help="使用 EDAS 架构（仅 salon 模式）")

# 在 main() 中
bridge = EdasOrchestratorBridge(config)
bridge.run(topic, agents, mode, use_edas=args.use_edas)
```

### 4.3 回归测试

```python
# tests/edas/test_regression.py

def test_salon_edas_matches_legacy():
    """相同 topic + 相同 soul + mock LLM → EDAS 和旧系统行为一致。"""
    mock_llm = MockLLM(load_fixture("salon_responses.json"))

    # 旧系统
    legacy = run_legacy_salon(mock_llm, topic="自由意志", agents=["A", "B", "C"])
    legacy_claims = legacy.claim_graph.to_dict()

    # 新系统
    edas = run_edas_salon(mock_llm, topic="自由意志", agents=["A", "B", "C"])
    edas_claims = edas.projections["claim_graph"].get_state()

    assert edas_claims.nodes == legacy_claims["claims"]
    # ... 更多断言
```

---

## 五、Phase 3：其余模式占位（1 天）

### 占位文件结构

```
src/edas/modes/
├── salon.py              ← Phase 1 完成
├── interview.py          ← 占位
├── debate.py             ← 占位
├── creative.py           ← 占位
└── murder_mystery.py     ← 占位

config/modes/
├── salon.yaml            ← Phase 1 完成
├── interview.yaml        ← 占位
├── debate.yaml           ← 占位
├── creative.yaml         ← 占位
└── murder_mystery.yaml   ← 占位
```

每个占位文件内容示例：

```python
# src/edas/modes/interview.py
"""Interview 模式 — 占位，待实现。"""
from edas.types import ModeState, ActionDef

class InterviewState(ModeState):
    topic_coverage: dict = {}
    memory: dict = {}

INTERVIEW_ACTIONS = [
    ActionDef(type="ask", description="提问", params_schema={"type": "object", "properties": {"question": {"type": "string"}}}),
    ActionDef(type="answer", description="回答", params_schema={"type": "object", "properties": {"content": {"type": "string"}}}),
    ActionDef(type="redirect", description="转问他人", params_schema={"type": "object", "properties": {"target": {"type": "string"}}}),
    ActionDef(type="summarize", description="阶段性总结", params_schema={"type": "object"}),
    ActionDef(type="idle", description="不行动", params_schema={"type": "object"}),
]
```

```yaml
# config/modes/interview.yaml
mode: interview
state_class: InterviewState
status: placeholder  # 标记为占位

actions: [ask, answer, redirect, summarize, idle]
rules: []
projections: {}
scheduler: round_robin_scheduler
context_providers: []
termination:
  max_rounds: 30
```

---

## 六、完整文件清单

### 新增文件

```
src/edas/
├── __init__.py
├── types.py
├── events.py
├── actions.py
├── scheduler.py
├── runtime.py
├── bridge.py
├── projections/
│   ├── __init__.py
│   ├── base.py
│   ├── claim_graph.py
│   └── memory.py
├── context/
│   ├── __init__.py
│   ├── assembler.py
│   ├── provider.py
│   └── salon_providers.py
└── modes/
    ├── __init__.py
    ├── salon.py
    ├── interview.py          # 占位
    ├── debate.py             # 占位
    ├── creative.py           # 占位
    └── murder_mystery.py     # 占位

config/modes/
├── salon.yaml
├── interview.yaml            # 占位
├── debate.yaml               # 占位
├── creative.yaml             # 占位
└── murder_mystery.yaml       # 占位

tests/edas/
├── __init__.py
├── conftest.py               # 共享 fixture
├── test_types.py
├── test_events.py
├── test_projection_base.py
├── test_actions.py
├── test_scheduler.py
├── test_context_assembler.py
├── test_claim_graph_projection.py
├── test_memory_projection.py
├── test_salon_providers.py
├── test_salon_mode.py
├── test_runtime.py
└── test_regression.py
```

### 修改文件（仅 Phase 2）

| 文件 | 修改内容 |
|------|---------|
| `src/main.py` | 新增 `--use-edas` 参数，调用 bridge |
| `src/core/orchestrator.py` | 不修改，bridge 在外部包装 |

---

## 七、并行执行时间线

```
          Day 1        Day 2        Day 3        Day 4        Day 5        Day 6        Day 7
          ──────────   ──────────   ──────────   ──────────   ──────────   ──────────   ──────────
并行组 A  types.py     events.py    test_types   test_events
          base.py      (完成)       test_base    (完成)
开发者 A  ─────────────────────────────────────────────────────────────────────────────────────────
并行组 B                            actions.py   scheduler.py salon_       salon_
                                    RuleEngine   context/     providers.py mode.py
开发者 B  ─────────────────────────────────────────────────────────────────────────────────────────
并行组 C                            claim_graph  memory       test_        test_
                                    projection   projection   providers    providers
开发者 C  ─────────────────────────────────────────────────────────────────────────────────────────
集成期                                                                       runtime.py   bridge.py
                                                                             test_runtime test_regression
验收期                                                                                        端到端
```

---

## 八、验收标准

| 标准 | 验证方式 |
|------|---------|
| 单元测试全绿 | `pytest tests/edas/ -v` |
| 现有测试不受影响 | `pytest tests/ -v`（旧代码未修改） |
| 沙龙端到端 | `python -m src.main --use-edas --topic "自由意志" --agents "..."` 跑完整会话 |
| ClaimGraph 一致性 | 回归测试：相同输入 → Projection 状态 == 旧 ClaimGraph 状态 |
| 占位模式不报错 | `--mode interview` 加载配置，给出"未实现"提示 |
