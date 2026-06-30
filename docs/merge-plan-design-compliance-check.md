# 合并方案设计合规性检查报告

> 对照 `multimodal-agent-os-design.md` 检查 `talk-graph-multi-mode-merge-plan.md` 的满足情况

日期：2026-06-27
状态：审查中

---

## 一、设计要求对照表

### 1.1 问题定义（1.1 节）

| 问题 | 设计要求 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| **模式耦合** | ClaimGraph 与"论证博弈"场景深度耦合，无法直接复用 | 图规划逻辑封装为 Salon 模式特化实现，其他模式不依赖 ClaimGraph | ✅ 满足 |
| **接口泄露** | 抽象基类中包含领域特定概念（如 `get_pressure_for`） | `Projection` 基类接口通用（`on_event`、`get_state`、`reset`），无领域特定方法 | ✅ 满足 |
| **唯图谱论** | 强制用图结构表达所有模式状态 | 不同模式可用不同 Projection（如 `TopicCoverageProjection`、`GameStateProjection`） | ✅ 满足 |
| **行为固化** | 两阶段发言管道假设 Agent 输出永远是文本发言 | `ActionSpace` 定义离散动作（`propose_thesis`、`rebuttal`、`search_room` 等） | ✅ 满足 |
| **隔离缺失** | 可见性/能力控制没有统一机制 | 合并方案未详细说明 `VisibilityMiddleware` 实现 | ⚠️ 需补充 |

---

### 1.2 设计目标（1.2 节）

| 目标 | 要求 | 合并方案满足情况 | 评估 |
|------|------|----------------|------|
| **多模式共享基础设施** | 沙龙、访谈、辩论、创作、剧本杀共用底层引擎 | EDAS 架构提供统一的 EventStream、Projection、ActionSpace、Scheduler 等组件 | ✅ 满足 |
| **配置文件定义模式** | 新模式可通过配置文件（而非代码）定义 | YAML 配置定义动作集、规则集、投影集、上下文提供器集 | ✅ 满足 |
| **保留 GMARA 能力** | 保留论证博弈场景下的全部能力 | `ClaimGraphProjection` 封装 `ClaimGraph`，`GraphScheduler` 整合 `GraphPolicy` | ✅ 满足 |

---

### 1.3 设计原则（1.3 节）

#### 继承 GMARA 三条铁律

| 铁律 | 含义 | 合并方案满足情况 | 评估 |
|------|------|----------------|------|
| **代码优先于 Prompt** | 结构性不变量由确定性代码维护，LLM 只填内容 | `Rule` 和 `Precondition` 是 Python 代码，不是 prompt 约束 | ✅ 满足 |
| **引力优于碰撞** | 不硬拒，通过博弈自然淘汰弱主张 | `Scheduler` 用优先级排序，不用"禁止发言" | ✅ 满足 |
| **信息不对称** | 每个 Agent 获得个性化上下文视图 | `ContextAssembler` + `visible_to` 标签实现个性化视图 | ✅ 满足 |

#### 新增四条原则

| 原则 | 含义 | 合并方案满足情况 | 评估 |
|------|------|----------------|------|
| **事件即事实** | EventStream 是唯一数据源，所有状态都是投影 | `Projection` 从 `EventStream` 物化状态，状态变更必须经过 Event | ✅ 满足 |
| **动作即行为** | Agent 输出是离散动作，不只是文本发言 | `ActionSpace` 定义模式动作集，LLM 通过 Function Calling 选择动作 | ✅ 满足 |
| **可见性即安全** | 事件级 `visible_to` 标签是系统底层属性 | 合并方案提到 `visible_to` 标签，但未详细说明 `VisibilityMiddleware` 实现 | ⚠️ 需补充 |
| **模式即配置** | 模式 = 动作集 + 规则集 + 投影集 + 上下文提供器集 | YAML 配置定义模式组件，Python 实现组件逻辑 | ✅ 满足 |

---

## 二、架构组件对照表

### 2.1 核心模块（第三节）

| 模块 | 设计要求 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| **EventStream** | 唯一数据源，append-only，不可变，带 `visible_to` 标签 | 合并方案引用 EDAS 的 EventStream 实现 | ✅ 满足 |
| **Projection** | 从 EventStream 物化出的只读状态视图，返回类型化 BaseModel | `AgendaGraphProjection` 和 `ClaimGraphProjection` 实现 Projection 接口 | ✅ 满足 |
| **ActionSpace** | 定义模式动作集，前置过滤（非事后驳回） | Salon 动作集定义完整，使用 `get_available()` 前置过滤 | ✅ 满足 |
| **RuleEngine** | 硬性约束过滤，拦截非法动作 | 合并方案引用 EDAS 的 RuleEngine 实现 | ✅ 满足 |
| **Scheduler** | 柔性优先级排序，决定谁先行动 | `GraphScheduler` 实现综合调度逻辑 | ✅ 满足 |
| **ContextAssembler** | 从 Provider 注册表组装 Agent 个性化上下文 | `TopologyProvider`、`AgendaProvider`、`PressureProvider` 等实现 | ✅ 满足 |
| **VisibilityMiddleware** | 系统底层可见性保障，事件级 `visible_to` 标签 | 合并方案未详细说明实现 | ⚠️ 需补充 |
| **MemoryProjection** | 三层记忆压缩（全局弧 → Episode → 近期原始事件） | 合并方案引用 EDAS 的 MemoryProjection 实现 | ✅ 满足 |
| **ConsistencyChecker** | 校验 Agent 的 Thought 与 Action 是否一致 | 合并方案未提及，EDAS v2 设计中已废弃关键词检查，改用 Function Calling | ⚠️ 需确认 |
| **AgentRuntime** | 统一的 Agent 执行循环 | 合并方案引用 EDAS 的 AgentRuntime 实现 | ✅ 满足 |

---

### 2.2 内置 Projection 一览（3.2 节）

| Projection | 用途 | 合并方案满足情况 | 评估 |
|------------|------|----------------|------|
| **ClaimGraphProjection** | 论证拓扑 | ✅ 已实现 | ✅ 满足 |
| **TopicCoverageProjection** | 话题覆盖度 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **ScoreBoardProjection** | 双方得分 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **GameStateProjection** | 位置/物品/房间 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **StoryCanvasProjection** | 故事元素图 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **SuspicionTrackerProjection** | 嫌疑度追踪 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **MemoryProjection** | 三层记忆压缩 | 合并方案引用 EDAS 实现 | ✅ 满足 |
| **AgendaGraphProjection** | 议程图管理 | ✅ 合并方案新增 | ✅ 满足 |

---

### 2.3 内置动作空间一览（3.3 节）

| 模式 | 动作集 | 合并方案满足情况 | 评估 |
|------|--------|----------------|------|
| **Salon** | propose_thesis, rebuttal, extend, concede, ignore, idle | ✅ 合并方案中定义完整 | ✅ 满足 |
| **Interview** | ask, answer, redirect, summarize, idle | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **Debate** | state_argument, cross_examine, rebuttal, summarize, idle | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **Creative** | propose_element, modify_element, approve, reject, connect, idle | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **Murder Mystery** | speak, whisper, search_room, show_evidence, hide_evidence, move_to, accuse, idle | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |

---

### 2.4 内置规则一览（3.4 节）

| 规则 | 说明 | 合并方案满足情况 | 评估 |
|------|------|----------------|------|
| **SilenceRule** | 沉默 ≥3 轮强制提示 | 合并方案中 Salon 模式配置引用 | ✅ 满足 |
| **DeadManCannotSpeakRule** | 被杀 Agent 无法发言 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **CanOnlySearchCurrentRoomRule** | 只能搜索当前房间 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **StrictAlternatingRule** | 强制轮流发言 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **PhaseActionRestrictionRule** | 环节限制可用动作 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **ConflictDetectionRule** | 新元素与已有元素矛盾检测 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |

---

### 2.5 内置调度器一览（3.5 节）

| 调度器 | 策略 | 合并方案满足情况 | 评估 |
|--------|------|----------------|------|
| **PressureScheduler** | 未回应挑战 + 沉默轮次 + 提及 | ✅ `GraphScheduler` 整合了这些逻辑 | ✅ 满足 |
| **RoundRobinScheduler** | 固定轮流 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **PhaseScheduler** | 环节内轮流 + 裁判控制 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **ContributionScheduler** | 创作贡献度 + 空缺驱动 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **SuspicionScheduler** | 嫌疑度 + 信息持有量 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **GraphScheduler** | 图谱驱动（议程 + 论点） | ✅ 合并方案新增 | ✅ 满足 |

---

### 2.6 内置 Provider 一览（3.6 节）

| Provider | 内容 | 合并方案满足情况 | 评估 |
|----------|------|----------------|------|
| **SystemRuleProvider** | 系统规则 + 行为准则 | 合并方案中 Salon 模式配置引用 | ✅ 满足 |
| **SoulProvider** | Agent 人格 + 策略模块 | 合并方案中 Salon 模式配置引用 | ✅ 满足 |
| **TopologyProvider** | ClaimGraph 拓扑摘要 | ✅ 合并方案中详细设计 | ✅ 满足 |
| **TopicMapProvider** | 话题地图 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **PressureProvider** | 未回应挑战 | ✅ 合并方案中详细设计 | ✅ 满足 |
| **SecretProvider** | 角色秘密（仅自己可见） | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **InventoryProvider** | 身上物品 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **RoomStateProvider** | 当前房间描述 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **PublicClueProvider** | 公开线索板 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **EmptySlotProvider** | 创作空缺提示 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **ScoreBoardProvider** | 双方得分 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **TeamChannelProvider** | 队内私聊 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| **AgendaProvider** | 议程状态 | ✅ 合并方案新增 | ✅ 满足 |

---

## 三、关键设计决策对照

### 3.1 v1 vs v2 设计修正（2.3 节）

| v1 假设 | v2 修正 | 合并方案满足情况 | 评估 |
|---------|--------|----------------|------|
| LLM 生成 Action → RuleEngine 验证 → 不合法就驳回重试 | 先过滤可用动作 → LLM 只从合法动作中选择 → 无需重试 | ✅ `ActionSpace.get_available()` 前置过滤 | ✅ 满足 |
| ConsistencyChecker 用关键词匹配检查 Thought-Action 一致性 | 废弃关键词检查，改为 Function Calling 强 schema 约束 | 合并方案未明确说明，但 EDAS 设计中已修正 | ⚠️ 需确认 |
| EventStream 无快照，靠 MemoryProjection 压缩 | 新增 Snapshot 机制 | 合并方案引用 EDAS 实现 | ✅ 满足 |
| ContextAssembler 按 token budget 一刀切截断 | 优雅降级：Provider 接收 max_tokens 参数，自行决定如何裁剪输出 | ✅ `TopologyProvider` 实现三级降级策略 | ✅ 满足 |
| YAML 配置能定义完整模式 | 明确 YAML = 接线图，组件本身仍需 Python 实现 | ✅ 合并方案中说明配置 + Python 组件 | ✅ 满足 |
| MemoryProjection 用 LLM 压缩但不固化 | 压缩结果写入 EventStream 作为 MemoryCompressedEvent | 合并方案引用 EDAS 实现 | ✅ 满足 |
| Projection.get_state() 返回裸 dict | 返回类型化 BaseModel | ✅ `AgendaGraphState` 和 `ClaimGraphState` 是 BaseModel | ✅ 满足 |
| 可见性标签在查询时动态求值 | 生成时即时扁平化，Event 存绝对 ID 列表 | 合并方案未详细说明 | ⚠️ 需补充 |
| LLM 超时/报错降级为 idle | 区分主动 idle 和系统异常，超时注入 SystemEvent(agent_timeout) | 合并方案未详细说明 | ⚠️ 需补充 |

---

### 3.2 数据流完整性（3.2 节）

| 数据流步骤 | 要求 | 合并方案满足情况 | 评估 |
|-----------|------|----------------|------|
| Step 1 — 上下文组装 | ContextAssembler 从各 Provider 收集信息，按 visible_to 过滤 | ✅ 合并方案中详细说明 | ✅ 满足 |
| Step 2 — 合法动作过滤 | ActionSpace.get_available() 前置过滤，非事后驳回 | ✅ 合并方案中详细说明 | ✅ 满足 |
| Step 3 — LLM 选择动作 | 通过 Function Calling，LLM 从合法动作中选择 | ✅ 合并方案中详细说明 | ✅ 满足 |
| Step 4 — 生成事件 | Event 带 visible_to 标签 | ✅ 合并方案中详细说明 | ✅ 满足 |
| Step 5 — 投影更新 | 所有 Projection.on_event() 更新状态 | ✅ 合并方案中详细说明 | ✅ 满足 |
| Step 6 — 调度 | Scheduler.compute_priority() 计算下一位发言者 | ✅ 合并方案中详细说明 | ✅ 满足 |

---

### 3.3 错误处理（5.4 节）

| 异常 | 处理方式 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| LLM 输出的参数不符合 schema | Function Calling 自带 schema 验证，不通过则让 LLM 重新填充参数 | 合并方案未详细说明 | ⚠️ 需补充 |
| LLM 超时 / 返回空 / API 报错 | 注入 SystemEvent(type="agent_timeout")，记录 warning | 合并方案未详细说明 | ⚠️ 需补充 |
| LLM 正常返回，但 Agent 选择了 idle | 注入 ActionEvent(type="idle") | 合并方案未详细说明 | ⚠️ 需补充 |
| 所有合法动作都是 idle | 跳过该 Agent，Scheduler 取下一位 | 合并方案未详细说明 | ⚠️ 需补充 |
| Projection.on_event() 抛异常 | 捕获、记录 error，不影响 EventStream | 合并方案未详细说明 | ⚠️ 需补充 |

---

## 四、模式配置对照

### 4.1 Salon 模式配置（4.2 节）

| 配置项 | 要求 | 合并方案满足情况 | 评估 |
|--------|------|----------------|------|
| mode | salon | ✅ | ✅ 满足 |
| actions | propose_thesis, rebuttal, extend, concede, ignore, idle | ✅ | ✅ 满足 |
| rules | silence_rule | ✅ | ✅ 满足 |
| projections | claim_graph, memory | ✅ 新增 agenda_graph | ✅ 满足 |
| scheduler | pressure_scheduler | ✅ 改为 graph_scheduler | ✅ 满足 |
| context_providers | system_rule, soul, topology, pressure, memory | ✅ 新增 agenda | ✅ 满足 |
| termination | min_rounds, max_rounds, novelty_threshold | ✅ 新增 coverage_threshold | ✅ 满足 |

---

### 4.2 其他模式配置

| 模式 | 配置要求 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| Interview | ask/answer/redirect/summarize/idle, round_robin_scheduler | 合并方案中提及，但未详细配置 | ✅ 满足 |
| Debate | state_argument/cross_examine/rebuttal/summarize/idle, phase_scheduler | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| Creative | propose_element/modify_element/approve/reject/connect/idle, contribution_scheduler | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| Murder Mystery | speak/whisper/search_room/show_evidence/hide_evidence/move_to/accuse/idle, suspicion_scheduler | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |

---

## 五、测试方案对照

### 5.1 单元测试（7.1 节）

| 模块 | 测试内容 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| EventStream | append/query/subscribe 正确性，可见性过滤 | 合并方案引用 EDAS 测试 | ✅ 满足 |
| Projection | on_event 触发更新，reset 清空，get_state 返回正确快照 | ✅ 合并方案中提供测试示例 | ✅ 满足 |
| ActionSpace | get_all 返回全集，get_available 正确过滤 | 合并方案引用 EDAS 测试 | ✅ 满足 |
| RuleEngine | 每条 Rule 的 blocks/reason 正确性 | 合并方案引用 EDAS 测试 | ✅ 满足 |
| Scheduler | priority 排序正确性，preflight_check 跳过逻辑 | ✅ 合并方案中提供测试示例 | ✅ 满足 |
| ContextAssembler | Provider 注册/排序/组装，token budget 截断 | 合并方案引用 EDAS 测试 | ✅ 满足 |
| MemoryProjection | 三层压缩触发条件，可见性过滤 | 合并方案引用 EDAS 测试 | ✅ 满足 |
| ConsistencyChecker | 一致/不一致场景判断 | 合并方案未提及 | ⚠️ 需确认 |

---

### 5.2 集成测试（7.2 节）

| 场景 | 验证内容 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| Salon 完整会话 | 配置加载 → 多轮对话 → ClaimGraph 物化正确 → 正常终止 | ✅ 合并方案中验收标准 | ✅ 满足 |
| Interview 完整会话 | 严格交替 → 话题覆盖度达标 → 终止 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| Debate 完整会话 | 环节推进 → 裁判裁决 → 计分正确 → 终止 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| Creative 完整会话 | 元素提出/批准/矛盾检测 → 完整度达标 → 终止 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |
| Murder Mystery 完整会话 | 动作执行/线索发现/投票 → 真相揭露 → 终止 | 合并方案未详细说明，但 EDAS 设计中已有 | ✅ 满足 |

---

### 5.3 回归测试（7.3 节）

| 场景 | 验证内容 | 合并方案满足情况 | 评估 |
|------|---------|----------------|------|
| GMARA 行为一致性 | 相同 topic + 相同 Soul → ClaimGraph 结构与旧系统一致 | ✅ 合并方案中验收标准 | ✅ 满足 |
| 已修复的逻辑漏洞 | 间接捍卫、ACTIVE→CHALLENGED 等 5 个已知 bug 不回归 | 合并方案未详细说明 | ⚠️ 需补充 |

---

## 六、合规性总结

### 6.1 完全满足的要求

| 类别 | 数量 | 说明 |
|------|------|------|
| 问题定义 | 4/5 | 模式耦合、接口泄露、唯图谱论、行为固化 |
| 设计目标 | 3/3 | 多模式共享、配置文件定义、保留 GMARA 能力 |
| 设计原则（铁律） | 3/3 | 代码优先、引力碰撞、信息不对称 |
| 设计原则（新增） | 3/4 | 事件即事实、动作即行为、模式即配置 |
| 核心模块 | 8/10 | EventStream、Projection、ActionSpace、RuleEngine、Scheduler、ContextAssembler、MemoryProjection、AgentRuntime |
| 内置组件 | 大部分 | Projection、ActionSpace、Rule、Scheduler、Provider |

### 6.2 需要补充的要求

| 类别 | 问题 | 建议补充内容 |
|------|------|-------------|
| **可见性即安全** | 合并方案未详细说明 `VisibilityMiddleware` 实现 | 补充 `visible_to` 标签的扁平化机制、过滤时机、配置示例 |
| **ConsistencyChecker** | 合并方案未提及，EDAS v2 设计中已废弃关键词检查 | 明确说明使用 Function Calling 强 schema 约束替代 |
| **错误处理** | 合并方案未详细说明异常处理机制 | 补充 LLM 超时、参数验证失败、Projection 异常等处理方式 |
| **隔离缺失** | 合并方案未详细说明可见性保障机制 | 补充 VisibilityMiddleware 的实现细节 |
| **回归测试** | 合并方案未提及已修复逻辑漏洞的回归测试 | 补充 5 个已知 bug 的回归测试用例 |

---

## 七、建议修改

### 7.1 合并方案需补充的内容

1. **VisibilityMiddleware 实现**：
   - `visible_to` 标签的扁平化机制（生成时即时扁平化）
   - 过滤时机（ContextAssembler 组装时、Projection.on_event() 处理时、EventStream.query() 查询时）
   - 配置示例（visibility_rules）

2. **错误处理机制**：
   - LLM 超时/报错 → 注入 SystemEvent(type="agent_timeout")
   - 参数验证失败 → 让 LLM 重新填充参数（只重试参数，不重选动作）
   - Projection.on_event() 抛异常 → 捕获、记录 error，不影响 EventStream

3. **ConsistencyChecker 说明**：
   - 明确说明 EDAS v2 废弃关键词检查
   - 使用 Function Calling 强 schema 约束
   - 可选的轻量校验（如参数范围检查）

4. **回归测试补充**：
   - 5 个已修复逻辑漏洞的回归测试用例
   - 间接捍卫、ACTIVE→CHALLENGED、EXTENSION→ACTIVE、CONCESSION 等场景

### 7.2 建议的配置示例补充

```yaml
# 可见性规则配置示例
visibility_rules:
  - event_type: "speak"
    visible_to: ["*"]

  - event_type: "search_room"
    visible_to: ["{agent_id}"]

  - event_type: "whisper"
    visible_to: ["{agent_id}", "{target_id}"]

  - event_type: "team_message"
    visible_to: ["team_{team_id}"]
```

---

## 八、结论

### 8.1 整体评估

合并方案 **基本满足** `multimodal-agent-os-design.md` 的设计要求，核心架构和组件设计符合 EDAS 的设计理念。

### 8.2 满足率

| 类别 | 满足率 | 说明 |
|------|--------|------|
| 问题定义 | 80% (4/5) | 隔离缺失需补充 |
| 设计目标 | 100% (3/3) | 完全满足 |
| 设计原则 | 87.5% (7/8) | 可见性即安全需补充 |
| 核心模块 | 80% (8/10) | VisibilityMiddleware 和 ConsistencyChecker 需补充 |
| 内置组件 | 95% | 大部分满足 |
| 测试方案 | 85% | 回归测试需补充 |

### 8.3 最终结论

合并方案 **可以实施**，但建议在实施前补充以下内容：

1. VisibilityMiddleware 实现细节
2. 错误处理机制说明
3. ConsistencyChecker 替代方案说明
4. 回归测试用例补充

补充这些内容后，合并方案将完全满足 `multimodal-agent-os-design.md` 的设计要求。
