# 多模态智能体操作系统架构设计 (EDAS)

> Event-Driven Agent System — 事件驱动的多模态智能体协作架构

版本：v1.0 (Draft)
日期：2026-06-22
状态：设计阶段

---

## 一、设计目的与背景

### 1.1 问题定义

当前 Salon 系统采用 GMARA（图谱驱动多智能体推理架构），以 ClaimGraph 为核心数据结构，实现了论证博弈场景下的图谱驱动调度。但存在以下局限：

1. **模式耦合**：ClaimGraph、GraphPolicy、两阶段发言管道等组件与"论证博弈"场景深度耦合，无法直接复用于访谈、创作、剧本杀等模式
2. **接口泄露**：抽象基类中包含领域特定概念（如 `get_pressure_for`），导致非论证模式实现别扭
3. **唯图谱论**：强制用图结构表达所有模式状态（如剧本杀的位置/背包），增加了不必要的复杂度
4. **行为固化**：两阶段发言管道（Route Decision + Speech Generation）假设 Agent 输出永远是文本发言，无法支持动作（搜索、移动、使用物品）
5. **隔离缺失**：可见性/能力控制没有统一机制，靠 prompt 约束而非系统保障

### 1.2 设计目标

构建一个**可扩展到多种对话/博弈模式**的智能体操作系统底层，使得：
- 沙龙论证、访谈、辩论队、情景创作、剧本杀等模式共享同一套基础设施
- 新模式可通过配置文件（而非代码）定义
- 保留 GMARA 在论证博弈场景下的全部能力

### 1.3 设计原则

**继承 GMARA 三条铁律**：
| 铁律 | 含义 |
|------|------|
| 代码优先于 Prompt | 结构性不变量由确定性代码维护，LLM 只填内容 |
| 引力优于碰撞 | 不硬拒，通过博弈自然淘汰弱主张 |
| 信息不对称 | 每个 Agent 获得个性化上下文视图 |

**新增四条原则**：
| 原则 | 含义 |
|------|------|
| 事件即事实 | EventStream 是唯一数据源，所有状态都是投影 |
| 动作即行为 | Agent 输出是离散动作（Action），不只是文本发言 |
| 可见性即安全 | 事件级可见性标签是系统底层属性，不是附加补丁 |
| 模式即配置 | 模式 = 动作集 + 规则集 + 投影集 + 上下文提供器集 |

---

## 二、核心架构

### 2.1 架构总览

```
┌─────────────────────────────────────────────────────────────┐
│                     Agent Runtime                            │
│  Context assembled → LLM → Action selected → Rule validated  │
│  → Event emitted → Projections updated → next Agent          │
└──────────┬──────────────────────────────────┬───────────────┘
           │                                  │
           ▼                                  ▼
┌─────────────────────┐          ┌──────────────────────────┐
│  Action Layer        │          │  Context Layer            │
│                      │          │                            │
│  ActionSpace         │          │  ContextAssembler          │
│  (模式动作集定义)     │          │  (Provider 注册表)         │
│                      │          │                            │
│  RuleEngine          │          │  Providers:                │
│  (硬性约束过滤)       │          │  - SystemRuleProvider      │
│                      │          │  - SoulProvider            │
│  Scheduler           │          │  - TopologyProvider        │
│  (柔性优先级排序)     │          │  - SecretProvider          │
│                      │          │  - InventoryProvider       │
│  ConsistencyChecker  │          │  - ...                     │
│  (Thought-Action 校验)│         │                            │
└──────────┬───────────┘          └──────────┬───────────────┘
           │                                  │
           ▼                                  ▼
┌─────────────────────────────────────────────────────────────┐
│                    Projection Layer                           │
│  从 EventStream 物化出的只读状态视图                           │
│                                                              │
│  ClaimGraph │ ScoreBoard │ TopicCoverage │ GameState │ ...   │
│  SuspicionTracker │ StoryCanvas │ WordCloud │ ...            │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                    Event Stream                               │
│  唯一数据源 · append-only · immutable · 带 visible_to 标签    │
│                                                              │
│  SpeechEvent │ ActionEvent │ PhaseTransition │ SystemEvent   │
└─────────────────────────────────────────────────────────────┘
```

### 2.2 与 GMARA 的关系

GMARA 是 EDAS 在"论证博弈"场景的**特化实现**：
- ClaimGraph → ClaimGraphProjection（从 EventStream 物化）
- GraphPolicy → SalonScheduler + SalonRules
- 两阶段发言 → SalonActionSpace（propose_thesis / rebuttal / extend / concede / ignore）
- InjectionRouter → ContextProvider 注册表中的若干 Provider

---

## 三、子模块设计

### 3.1 EventStream（事件流）

**职责**：系统的唯一数据源，所有事实的不可变记录。

**核心接口**：
```python
class Event:
    id: str
    round: int
    agent_id: str
    type: str                    # 事件类型
    payload: dict                # 模式特定数据
    visible_to: list[str]        # 可见性标签 ["*"] = 所有人
    timestamp: str

class EventStream:
    def append(self, event: Event) -> None: ...
    def query(self, filter: EventFilter) -> list[Event]: ...
    def subscribe(self, projection: Projection) -> None: ...
    def latest_state(self) -> dict: ...
```

**关键设计**：
- append-only，不可变
- 每个 Event 携带 `visible_to` 标签
- Projection 通过 subscribe 监听新事件

### 3.2 Projection（投影）

**职责**：从 EventStream 物化出的只读状态视图。

**核心接口**：
```python
class Projection(ABC):
    @abstractmethod
    def on_event(self, event: Event) -> None: ...

    @abstractmethod
    def get_state(self) -> dict: ...

    @abstractmethod
    def reset(self) -> None: ...
```

**内置投影**：
| 投影 | 用途 | 模式 |
|------|------|------|
| ClaimGraphProjection | 论证拓扑 | Salon, Debate |
| TopicCoverageProjection | 话题覆盖度 | Interview |
| ScoreBoardProjection | 双方得分 | Debate |
| GameStateProjection | 位置/物品/房间 | Murder Mystery |
| StoryCanvasProjection | 故事元素图 | Creative |
| SuspicionTrackerProjection | 嫌疑度追踪 | Murder Mystery |
| MemoryProjection | 三层记忆压缩 | 所有模式 |

### 3.3 ActionSpace（动作空间）

**职责**：定义模式中 Agent 可以执行的所有动作。

**核心接口**：
```python
class ActionDef:
    type: str                    # 动作类型标识
    description: str             # 给 LLM 看的描述
    params_schema: dict          # JSON Schema
    preconditions: list[Precond] # 前置条件

class ActionSpace:
    def get_all(self) -> list[ActionDef]: ...
    def get_available(self, agent_id: str, state: dict, rules: list[Rule]) -> list[ActionDef]: ...
```

**内置动作空间**：
| 模式 | 动作集 |
|------|--------|
| Salon | propose_thesis, rebuttal, extend, concede, ignore, idle |
| Interview | ask, answer, redirect, summarize, idle |
| Debate | state_argument, cross_examine, rebuttal, summarize, idle |
| Creative | propose_element, modify_element, approve, reject, connect, idle |
| Murder Mystery | speak, whisper, search_room, show_evidence, hide_evidence, move_to, accuse, idle |

**动态掩码**：`get_available()` 根据前置条件 + RuleEngine 过滤，最多暴露 N 个动作。

### 3.4 RuleEngine（规则引擎）

**职责**：硬性约束过滤，拦截非法动作。

**核心接口**：
```python
class Rule(ABC):
    @abstractmethod
    def blocks(self, action: ActionDef, agent_id: str, state: dict) -> bool: ...

    @abstractmethod
    def reason(self) -> str: ...

class RuleEngine:
    def validate(self, action: Action, agent_id: str, state: dict) -> ValidationResult: ...
    def get_blocked_reasons(self, action: ActionDef, agent_id: str, state: dict) -> list[str]: ...
```

**内置规则**：
| 规则 | 说明 | 适用模式 |
|------|------|---------|
| SilenceRule | 沉默 ≥3 轮强制提示 | 所有 |
| DeadManCannotSpeakRule | 被杀 Agent 无法发言 | Murder Mystery |
| CanOnlySearchCurrentRoomRule | 只能搜索当前房间 | Murder Mystery |
| StrictAlternatingRule | 强制轮流发言 | Interview |
| PhaseActionRestrictionRule | 环节限制可用动作 | Debate |
| ConflictDetectionRule | 新元素与已有元素矛盾检测 | Creative |

### 3.5 Scheduler（调度器）

**职责**：柔性优先级排序，决定谁先行动。含预检机制。

**核心接口**：
```python
class Scheduler(ABC):
    @abstractmethod
    def compute_priority(self, agents: list, state: dict, projections: dict) -> PriorityResult: ...

    @abstractmethod
    def should_continue(self, state: dict, projections: dict) -> bool: ...

    def preflight_check(self, agent_id: str, state: dict, rules: RuleEngine) -> bool:
        """预检：该 Agent 是否有 >0 个合法动作？"""
        ...

class PriorityResult:
    ranked_ids: list[str]
    scores: dict[str, float]
    skip_ids: list[str]  # 预检跳过的 Agent
```

**内置调度器**：
| 调度器 | 策略 | 适用模式 |
|--------|------|---------|
| PressureScheduler | 未回应挑战 + 沉默轮次 + 提及 | Salon |
| RoundRobinScheduler | 固定轮流 | Interview |
| PhaseScheduler | 环节内轮流 + 裁判控制 | Debate |
| ContributionScheduler | 创作贡献度 + 空缺驱动 | Creative |
| SuspicionScheduler | 嫌疑度 + 信息持有量 | Murder Mystery |

### 3.6 ContextAssembler（上下文组装器）

**职责**：从 Provider 注册表组装 Agent 的个性化上下文。

**核心接口**：
```python
class ContextProvider(ABC):
    @abstractmethod
    def inject(self, agent_id: str, state: dict) -> str | None: ...

class ContextAssembler:
    def register(self, provider: ContextProvider, priority: int = 0) -> None: ...
    def assemble(self, agent_id: str, state: dict, token_budget: int) -> str: ...
```

**内置 Provider**：
| Provider | 内容 | 适用模式 |
|----------|------|---------|
| SystemRuleProvider | 系统规则 + 行为准则 | 所有 |
| SoulProvider | Agent 人格 + 策略模块 | 所有 |
| TopologyProvider | ClaimGraph 拓扑摘要 | Salon, Debate |
| TopicMapProvider | 话题地图 | Interview |
| PressureProvider | 未回应挑战 | Salon |
| SecretProvider | 角色秘密（仅自己可见） | Murder Mystery |
| InventoryProvider | 身上物品 | Murder Mystery |
| RoomStateProvider | 当前房间描述 | Murder Mystery |
| PublicClueProvider | 公开线索板 | Murder Mystery |
| EmptySlotProvider | 创作空缺提示 | Creative |
| ScoreBoardProvider | 双方得分 | Debate |
| TeamChannelProvider | 队内私聊 | Debate |

### 3.7 MemoryProjection（记忆投影）

**职责**：将原子事件压缩为层级摘要，防止上下文爆炸。

**三层结构**：
```
Layer 1: 全局弧摘要（最压缩，覆盖整个会话）
Layer 2: Episode 摘要（中等压缩，每 K 轮压缩一次）
Layer 3: 最近原始事件（不压缩，保留最近 N 轮）
```

**关键设计**：
- 压缩用小模型（7B），不消耗大模型 token 预算
- 可见性过滤在每一层都生效
- Agent 看到的是"倒金字塔"——越远越压缩

### 3.8 VisibilityMiddleware（可见性中间件）

**职责**：系统底层的可见性保障，不是某个模式的附加品。

**核心机制**：
- Event 携带 `visible_to` 标签（`["*"]` = 所有人，`["agent_1"]` = 仅 agent_1）
- ContextAssembler 在组装时自动过滤不可见事件
- Projection 在构建状态时按可见性过滤
- 模式可定义默认可见性规则（如"同队成员可见对方私聊"）

### 3.9 ConsistencyChecker（一致性检查器）

**职责**：校验 Agent 的 Thought 与 Action 是否一致。

**核心接口**：
```python
class ConsistencyChecker:
    def check(self, thought: str, action: Action) -> ConsistencyResult: ...

class ConsistencyResult:
    consistent: bool
    confidence: float
    hint: str | None  # 不一致时的纠正提示
```

**实现方式**：规则匹配（关键词检查），不调用 LLM。只在判断为"可能不一致"时让 Agent 重试。

### 3.10 AgentRuntime（Agent 运行时）

**职责**：统一的 Agent 执行循环。

**执行流程**：
```
1. ContextAssembler 组装上下文
2. 动态掩码过滤可用动作
3. LLM 输出 ActionWithMeta (thought + action)
4. ConsistencyChecker 校验 Thought-Action 一致性
5. RuleEngine 验证 Action 合法性
6. 冲突？→ 注入驳回事件 → 回到步骤 1（最多重试 2 次）
7. 合法？→ 生成 Event → append 到 EventStream
8. 所有 Projection 更新
```

**关键约束**：
- 最多重试 2 次（与 SoftGateway 一致）
- 重试失败 → 强制执行 Idle 动作，记录 warning
- Function Calling 优先于 JSON 输出（更可靠的 schema 验证）

---

## 四、模式配置示例

### 4.1 Salon（论证博弈）

```yaml
mode: salon
actions: [propose_thesis, rebuttal, extend, concede, ignore, idle]
rules: [silence_rule, role_constraint_rule]
projections: [claim_graph, memory]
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

### 4.2 Interview（访谈）

```yaml
mode: interview
actions: [ask, answer, redirect, summarize, idle]
rules: [strict_alternating_rule, max_rounds_per_topic]
projections: [topic_coverage, memory]
scheduler: round_robin_scheduler
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topic_map, priority: 20}
  - {provider: memory, priority: 30}
termination:
  coverage_threshold: 0.8
```

### 4.3 Debate Team（辩论队）

```yaml
mode: debate
actions: [state_argument, cross_examine, rebuttal, summarize, idle]
rules: [phase_action_restriction, team_constraint, silence_rule]
projections: [claim_graph, score_board, memory]
scheduler: phase_scheduler
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topology, priority: 20}
  - {provider: score_board, priority: 25}
  - {provider: team_channel, priority: 30}
  - {provider: memory, priority: 40}
termination:
  phases: [opening, cross_exam, free_debate, closing]
```

### 4.4 Creative（情景创作）

```yaml
mode: creative
actions: [propose_element, modify_element, approve, reject, connect, idle]
rules: [conflict_detection_rule, diversity_rule]
projections: [story_canvas, memory]
scheduler: contribution_scheduler
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: story_canvas, priority: 20}
  - {provider: empty_slot, priority: 30}
  - {provider: memory, priority: 40}
termination:
  completeness_threshold: 0.8
  no_unresolved_conflicts: true
```

### 4.5 Murder Mystery（剧本杀）

```yaml
mode: murder_mystery
actions: [speak, whisper, search_room, show_evidence, hide_evidence, move_to, accuse, idle]
rules: [dead_man_cannot_speak, can_only_search_current_room, must_have_evidence_to_accuse, max_actions_per_round]
projections: [game_state, suspicion_tracker, clue_board, memory]
scheduler: suspicion_scheduler
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: character_secret, priority: 10}
  - {provider: room_state, priority: 20}
  - {provider: inventory, priority: 25}
  - {provider: public_clue, priority: 30}
  - {provider: memory, priority: 40}
termination:
  trigger: vote
  vote_after_all_clues_found: true
```

---

## 五、风险控制

| 风险 | 补丁 | 实现位置 |
|------|------|---------|
| 并发冲突 | 动作队列 + 冲突驳回事件 | ActionQueue |
| 上下文爆炸 | 三层记忆压缩（小模型后台压缩） | MemoryProjection |
| 动作空间爆炸 | 动态动作掩码（前置条件 + 规则过滤） | ActionSpace.get_available() |
| Thought-Action 分裂 | 关键词规则检查 + 重试 | ConsistencyChecker |
| 规则死锁 | Idle 兜底动作 + Scheduler 预检 | ActionSpace + Scheduler.preflight_check() |

---

## 六、实现路线图

| 阶段 | 目标 | 产出 | 预估工期 |
|------|------|------|---------|
| Phase 0 | 抽象接口定义 | Event/Action/Rule/Projection/Provider 基类 | 2-3 天 |
| Phase 1 | Salon 迁移 | GMARA → ClaimGraphProjection，验证行为一致 | 3-4 天 |
| Phase 2 | Interview 模式 | 最简非对称模式，验证架构泛化 | 2-3 天 |
| Phase 3 | Creative 模式 | 非论证博弈验证，矛盾检测 | 3-4 天 |
| Phase 4 | Debate 模式 | 结构化环节 + 阵营对抗 + 裁判 | 3-4 天 |
| Phase 5 | Murder Mystery | 信息不对称 + 动作流 + 投票 | 4-5 天 |

---

## 七、测试方案

### 7.1 单元测试

| 模块 | 测试内容 |
|------|---------|
| EventStream | append/query/subscribe 正确性，可见性过滤 |
| Projection | on_event 触发更新，reset 清空，get_state 返回正确快照 |
| ActionSpace | get_all 返回全集，get_available 正确过滤 |
| RuleEngine | 每条 Rule 的 blocks/reason 正确性 |
| Scheduler | priority 排序正确性，preflight_check 跳过逻辑 |
| ContextAssembler | Provider 注册/排序/组装，token budget 截断 |
| MemoryProjection | 三层压缩触发条件，可见性过滤 |
| ConsistencyChecker | 一致/不一致场景判断 |

### 7.2 集成测试

| 场景 | 验证内容 |
|------|---------|
| Salon 完整会话 | 配置加载 → 多轮对话 → ClaimGraph 物化正确 → 正常终止 |
| Interview 完整会话 | 严格交替 → 话题覆盖度达标 → 终止 |
| Debate 完整会话 | 环节推进 → 裁判裁决 → 计分正确 → 终止 |
| Creative 完整会话 | 元素提出/批准/矛盾检测 → 完整度达标 → 终止 |
| Murder Mystery 完整会话 | 动作执行/线索发现/投票 → 真相揭露 → 终止 |

### 7.3 回归测试

| 场景 | 验证内容 |
|------|---------|
| GMARA 行为一致性 | 相同话题 + 相同 Soul → ClaimGraph 结构与旧系统一致 |
| 5 个已修复的逻辑漏洞 | 间接捍卫、ACTIVE→CHALLENGED、EXTENSION→ACTIVE、CONCESSION |

### 7.4 压力测试

| 场景 | 参数 | 验证内容 |
|------|------|---------|
| 长会话 | 200+ 轮 | MemoryProjection 压缩正常，上下文不溢出 |
| 多 Agent | 8+ 人 | Scheduler 排序正确，无饿死 |
| 并发动作 | 5 Agent 同时提交 | ActionQueue 串行执行，冲突驳回正确 |
| 大动作空间 | 15+ 动作 | 动态掩码正确过滤，LLM 选择准确率 >90% |

### 7.5 LLM 质量测试

| 指标 | 目标 | 测量方式 |
|------|------|---------|
| 动作选择准确率 | >90% | 人工标注 + 自动对比 |
| Thought-Action 一致性 | >85% | ConsistencyChecker 自动检测 |
| 参数填充完整率 | >95% | Schema 验证 |
| 重试率 | <10% | 统计 RuleEngine 驳回次数 |

---

## 八、开源参考

| 项目 | 借鉴点 | 参考模块 |
|------|--------|---------|
| OpenHands | EventStream 完整实现 | `openhands/events/stream.py` |
| LangGraph | 状态机 + checkpoint + 条件路由 | `langgraph/graph/state.py` |
| MetaGPT | Environment 总线 + Role-Action 绑定 | `metagpt/environment.py` |
| Stanford AI Town | 记忆流 + 反思压缩 | `generative_agents/memory.py` |
| Voyager | 动作空间 + 环境状态 + Skill Library | `voyager/agent.py` |
| CrewAI | 模式配置化理念 | `crewai/crew.py` |
