# EDAS v2 设计评审 — 问题与解决方案

> 针对 `edas-v2-design.md` (v2.1) 的评审补丁

日期：2026-06-22

---

## 一、关键问题

### 1.1 state 裸 dict 传递破坏类型安全承诺

**问题**：Projection 花了大量篇幅论证应返回类型化 BaseModel，但 ActionSpace、Rule、Provider 的接口全是裸 dict。类型安全在模块边界断裂。

**方案：引入 ModeState 聚合模型**

每个模式定义一个 `ModeState` 聚合类，由运行时从各 Projection 自动构建：

```python
# --- 基类 ---
class ModeState(BaseModel):
    """所有模式状态聚合的基类。frozen 保证只读。"""
    class Config:
        frozen = True

# --- 各模式实现 ---
class SalonState(ModeState):
    claim_graph: ClaimGraphState
    memory: MemoryState

class MurderMysteryState(ModeState):
    game: GameState
    suspicion: SuspicionState
    clues: ClueBoardState
    memory: MemoryState

# --- 运行时聚合 ---
class StateBuilder:
    def __init__(self, projections: dict[str, Projection], state_class: type[ModeState]):
        self.projections = projections
        self.state_class = state_class

    def build(self) -> ModeState:
        fields = {name: proj.get_state() for name, proj in self.projections.items()}
        return self.state_class(**fields)
```

**接口修订**：

```python
# 修订前                                    # 修订后
ActionSpace.get_available(agent_id, dict)  → ActionSpace.get_available(agent_id, ModeState)
Precondition.check: (str, dict) -> bool   → Precondition.check: (str, ModeState) -> bool
ContextProvider.inject(agent_id, dict, ..) → ContextProvider.inject(agent_id, ModeState, ..)
Rule.blocks(action, agent_id, dict)        → Rule.blocks(action, agent_id, ModeState)
Scheduler.compute_priority(agents, dict,..)→ Scheduler.compute_priority(agents, ModeState,..)
```

**YAML 配置增加 state_class**：

```yaml
mode: murder_mystery
state_class: MurderMysteryState   # 声明聚合状态类型

projections:
  game_state: GameStateProjection
  suspicion_tracker: SuspicionTrackerProjection
  memory: MemoryProjection
```

---

### 1.2 Precondition lambda 不可序列化

**问题**：`Precondition.check` 是 lambda，无法序列化到 YAML，堵死了"YAML 定义动作"的路。

**方案：注册表模式 + 名称引用**

```python
class PreconditionRegistry:
    """前置条件注册表。check 函数通过字符串名引用，可序列化。"""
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

# --- 注册检查函数 ---
@PreconditionRegistry.register("character_alive")
def check_character_alive(agent_id: str, state: ModeState) -> bool:
    return state.game.characters[agent_id].alive

@PreconditionRegistry.register("in_room")
def check_in_room(agent_id: str, state: ModeState) -> bool:
    return state.game.characters[agent_id].room is not None

@PreconditionRegistry.register("has_evidence")
def check_has_evidence(agent_id: str, state: ModeState) -> bool:
    return any("evidence" in i for i in state.game.characters[agent_id].inventory)

# --- 修订后的 ActionDef ---
@dataclass
class Precondition:
    check_name: str   # 注册表名称，可序列化
    reason: str

@dataclass
class ActionDef:
    type: str
    description: str
    params_schema: dict
    preconditions: list[Precondition]

    def check_preconditions(self, agent_id: str, state: ModeState) -> tuple[bool, str | None]:
        for pre in self.preconditions:
            fn = PreconditionRegistry.get(pre.check_name)
            if not fn(agent_id, state):
                return False, pre.reason
        return True, None
```

**YAML 可序列化的动作定义**：

```yaml
actions:
  - type: search_room
    description: "搜索当前房间的指定位置"
    params_schema:
      type: object
      properties:
        target: { type: string }
      required: [target]
    preconditions:
      - check_name: character_alive
        reason: "死亡角色不能行动"
      - check_name: in_room
        reason: "角色必须在某个房间内"
```

---

## 二、设计疑点

### 2.1 Projection 订阅 vs 回放冲突

**问题**：`append()` 会 push 通知所有 Projection，但恢复时从 Snapshot 回放事件会重复触发副作用（Snapshot 触发、外部通知等）。

**方案：ReplayGuard 上下文管理器**

```python
class Projection(ABC):
    def __init__(self):
        self._replay_mode = False

    @contextmanager
    def replay_guard(self):
        """回放期间禁用副作用。"""
        old = self._replay_mode
        self._replay_mode = True
        try:
            yield
        finally:
            self._replay_mode = old

    # 子类实现拆为两部分：
    @abstractmethod
    def _process_event(self, event: Event) -> None:
        """核心状态更新，始终执行。"""

    def _on_event_side_effect(self, event: Event) -> None:
        """副作用钩子，回放时自动跳过。"""
        pass

    # on_event 的默认实现串联两者
    def on_event(self, event: Event) -> None:
        self._process_event(event)
        if not self._replay_mode:
            self._on_event_side_effect(event)
```

**恢复流程**：

```python
def recover_projection(proj: Projection, event_stream: EventStream, snapshot_store):
    snapshot = snapshot_store.load(proj.projection_id)
    if snapshot:
        proj.load_snapshot(snapshot)

    events = event_stream.query(after=snapshot.event_id if snapshot else None)
    with proj.replay_guard():
        for event in events:
            proj.on_event(event)
```

---

### 2.2 Snapshot 触发时机不明确

**问题**："每 20 轮"不清楚是事件数还是轮次数，也不清楚在 Agent 行动中间还是轮次结束。

**方案：明确为"轮次边界触发"**

```python
class AgentRuntime:
    def run_round(self, agents: list[str]):
        state_snapshot = self.state_builder.build()
        priority = self.scheduler.compute_priority(agents, state_snapshot, self.projections)

        for agent_id in priority.ranked_ids:
            self.execute(agent_id, state_snapshot)

        # ← 所有 Agent 行动完毕后，检查 Snapshot
        self._check_snapshot()

    def _check_snapshot(self):
        if self.round_count % self.snapshot_interval == 0:
            for proj in self.projections:
                proj.save_snapshot()
```

**关键约束**：
- Snapshot 只在轮次边界触发，不在单个 Agent 行动中间
- Snapshot 操作同步阻塞主循环（保证一致性）
- 恢复公式：`State = Snapshot.state + replay(之后的事件)`

---

### 2.3 Scheduler ↔ ActionSpace 隐式循环

**问题**：Scheduler → ActionSpace → Projection → EventStream → AgentRuntime → Scheduler 形成依赖环。

**分析**：这其实不是循环依赖——Scheduler 读的是"本轮开始时"的状态快照，不是 Agent 行动后的实时状态。但文档需要显式声明。

**方案：在主循环中明确快照时机**

```python
class AgentRuntime:
    def run_round(self, agents: list[str]):
        # 1. 轮次开始时快照（Scheduler 从此快照读取，不受后续变更影响）
        state_snapshot = self.state_builder.build()

        # 2. Scheduler 基于快照计算优先级
        priority = self.scheduler.compute_priority(agents, state_snapshot, self.projections)

        # 3. Agent 按优先级串行行动（行动会更新 Projection，但 Scheduler 已完成计算）
        for agent_id in priority.ranked_ids:
            self.execute(agent_id, state_snapshot)
```

数据流是**单向**的，不是循环：

```
Scheduler ──读快照──► StateBuilder ──聚合──► Projections
    │                                          ▲
    │ 输出 PriorityResult                      │ on_event()
    ▼                                          │
AgentRuntime ──execute──► EventStream ──append─┘
```

---

### 2.4 "模式即配置"承诺过度

**问题**：文档暗示 YAML 能定义完整模式，实际一个新模式需要 300-500 行 Python。

**方案：诚实修正措辞**

原文案："新模式 = 一份 YAML 配置 + 若干 Python 组件类"

修正为：

> 新模式接入需要两部分工作：
> 1. **YAML 接线图**（~30-50 行）：声明使用哪些组件
> 2. **Python 组件实现**（~200-400 行）：实现具体逻辑
>
> | 组件类型 | 每个组件代码量 | 剧本杀需要数量 |
> |---------|-------------|-------------|
> | Projection | 50-100 行 | 3-4 个 |
> | Rule | 20-30 行 | 3-4 个 |
> | Provider | 30-50 行 | 3-4 个 |
> | Scheduler | 50-100 行 | 1 个 |
> | **合计** | | **300-500 行** |
>
> 对比不使用 EDAS 从零写一个剧本杀模式：~750 行，且与现有代码无复用。
>
> EDAS 的价值不在于"写 YAML 就能跑"，而在于：
> - 复用 EventStream、ContextAssembler、ActionSpace 等基础设施
> - 新组件有明确的接口契约
> - 可见性、调度、上下文组装等横切关注点自动处理

---

## 三、补充设计

### 3.1 Event 版本与迁移策略

**问题**：Event payload schema 变更后，旧事件无法被新 Projection 处理。

**方案**：Event 增加 `schema_version` 字段，配合 MigrationRule。

```python
@dataclass
class Event:
    # ... 现有字段 ...
    schema_version: int = 1  # 新增

class MigrationRule(ABC):
    @abstractmethod
    def migrate(self, event: Event) -> Event:
        """将旧版本 payload 升级到新版本。原 Event 不变，返回新实例。"""

class EventMigrator:
    def __init__(self):
        self.migrations: dict[tuple[str, int, int], MigrationRule] = {}

    def register(self, event_type: str, from_ver: int, to_ver: int, rule: MigrationRule):
        self.migrations[(event_type, from_ver, to_ver)] = rule

    def migrate(self, event: Event, target_version: int) -> Event:
        current = event.schema_version
        while current < target_version:
            rule = self.migrations.get((event.type, current, current + 1))
            if not rule:
                raise MigrationError(f"No migration for {event.type} v{current}→v{current+1}")
            event = rule.migrate(event)
            current += 1
        return event

# --- 使用示例 ---
class SearchRoomV1ToV2(MigrationRule):
    """v1→v2: target 字段改名为 slot"""
    def migrate(self, event: Event) -> Event:
        new_payload = {**event.payload}
        if "target" in new_payload:
            new_payload["slot"] = new_payload.pop("target")
        return Event(**{**event.__dict__, "payload": new_payload, "schema_version": 2})
```

**实施时机**：短期不需要，首次遇到 schema 变更时再实现。

---

### 3.2 明确并发模型

**问题**：文档未讨论同步/异步。

**方案**：明确为**单线程事件循环 + 协程 I/O**。

| 操作 | 同步/异步 | 原因 |
|------|---------|------|
| ContextAssembler.assemble() | 同步 | 纯内存操作 |
| ActionSpace.get_available() | 同步 | 纯内存操作 |
| LLM function_call | **异步** | 网络 I/O |
| EventStream.append() | 同步 | 纯内存操作 + 同步通知 Projection |
| Projection.on_event() | 同步 | 纯内存操作 |
| Scheduler.compute_priority() | 同步 | 纯内存操作 |

**串行保证**：一轮之内，Agent 按 Scheduler 排序串行执行。跨轮不需要锁（单线程）。

**V2 并行扩展预案**：如需 Agent 并行行动，引入 BatchEventStream：

```python
class BatchEventStream:
    def begin_batch(self):
        self._batch: list[Event] = []

    def queue(self, event: Event):
        self._batch.append(event)

    def commit_batch(self):
        for event in self._batch:
            self._append_and_notify(event)
        self._batch = []
```

---

### 3.3 统一终止决策入口

**问题**：YAML 的 `termination` 配置与 `Scheduler.should_continue()` 的关系不明确。

**方案**：引入 `TerminationPolicy`，由 Scheduler 持有并调用。

```python
class TerminationPolicy:
    def __init__(self, config: dict):
        self.min_rounds = config.get("min_rounds", 0)
        self.max_rounds = config.get("max_rounds", float("inf"))
        self.novelty_threshold = config.get("novelty_threshold", None)
        self.coverage_threshold = config.get("coverage_threshold", None)
        self.trigger = config.get("trigger", None)

    def should_continue(self, round: int, projections: dict) -> tuple[bool, str]:
        if round >= self.max_rounds:
            return False, f"达到最大轮次 {self.max_rounds}"
        if round < self.min_rounds:
            return True, f"未达到最小轮次 {self.min_rounds}"
        if self.novelty_threshold is not None:
            cg = projections.get("claim_graph")
            if cg and cg.get_state().novelty_score < self.novelty_threshold:
                return False, "新论点枯竭"
        if self.coverage_threshold is not None:
            tc = projections.get("topic_coverage")
            if tc and tc.get_state().coverage_percent >= self.coverage_threshold:
                return False, "话题覆盖达标"
        return True, "继续讨论"

class Scheduler(ABC):
    def __init__(self, termination: TerminationPolicy):
        self.termination = termination

    def should_continue(self, round: int, projections: dict) -> bool:
        cont, reason = self.termination.should_continue(round, projections)
        if not cont:
            logger.info(f"终止讨论: {reason}")
        return cont
```

---

### 3.4 测试迁移策略

**问题**：现有测试在迁移后如何保证兼容性。

**方案：三层测试**

| 层 | 测试什么 | 何时写 |
|---|---------|-------|
| **接口契约测试** | Projection/ActionSpace/Scheduler 等基类的通用契约（幂等性、返回类型、idle 兜底等） | Phase 0 |
| **GMARA 回归测试** | ClaimGraphProjection 与原 ClaimGraph 相同输入 → 相同状态 | Phase 1 |
| **端到端集成测试** | 完整模式配置 → mock LLM → 验证输出结构 | Phase 1+ |

```python
# 接口契约测试示例
class TestProjectionContract:
    def test_get_state_returns_frozen_model(self, projection):
        state = projection.get_state()
        assert isinstance(state, BaseModel)
        with pytest.raises(ValidationError):
            state.__dict__["new_field"] = "fail"

    def test_on_event_is_idempotent(self, projection, event):
        projection.on_event(event)
        s1 = projection.get_state()
        projection.on_event(event)  # 重复
        s2 = projection.get_state()
        assert s1 == s2

# GMARA 回归测试示例
def test_claim_lifecycle_matches_original():
    events = [thesis("A", "X"), rebuttal("B", "A"), concede("A", "B")]
    new = ClaimGraphProjection()
    old = ClaimGraph()
    for e in events:
        new.on_event(e)
        old.apply_operation(e.payload)
    assert new.get_state().nodes == old.nodes
    assert new.get_state().edges == old.edges
```

---

## 四、实施优先级

| 优先级 | 方案 | 理由 |
|--------|------|------|
| **P0** | 1.1 ModeState + 1.2 注册表 | 影响所有接口定义，Phase 0 必须确定 |
| **P0** | 2.4 修正措辞 | 文档修正，立即执行 |
| **P1** | 2.1 ReplayGuard | 影响 Projection 基类设计 |
| **P1** | 2.2 Snapshot 时机 + 3.3 终止策略 | 影响 AgentRuntime 设计 |
| **P2** | 2.3 数据流声明 | 纯文档，不影响代码 |
| **P2** | 3.2 并发模型 | 当前单线程够用 |
| **P3** | 3.1 Event 版本 | 首次 schema 变更时再实现 |
| **P3** | 3.4 测试策略 | Phase 1 时实施 |
