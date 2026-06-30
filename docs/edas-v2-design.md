# EDAS v2 — 多模态智能体操作系统架构设计

> Event-Sourced Agent System · 细化版

版本：v2.1
日期：2026-06-22

---

## 一、这个系统要解决什么问题

### 1.1 现状

当前 Salon 系统（GMARA）只能做一件事：**论证博弈**——多个哲学家围绕一个命题展开攻防。
核心数据结构 ClaimGraph（论点拓扑图）与调度策略 GraphPolicy 深度绑定，换一个场景就用不了。

**具体痛点**：

| 痛点 | 例子 |
|------|------|
| 模式耦合 | ClaimGraph 强制用"论点-挑战"关系表达所有状态。剧本杀的位置/背包硬塞进图结构，别扭 |
| 接口泄露 | 抽象基类里有 `get_pressure_for()` 这种论证专属方法，访谈模式实现时只能写空方法 |
| 行为固化 | 两阶段管道（Route Decision → Speech Generation）假设 Agent 输出永远是"文本发言"，无法输出"搜查房间"、"使用道具"这类动作 |
| 隔离缺失 | 可见性靠 prompt 里写"你不知道 X"，没有系统级保障，LLM 容易"偷看" |

### 1.2 目标

**一句话**：让"论证博弈、访谈、辩论、创作、剧本杀"共用一套底层引擎，新模式靠配置 + 少量 Python 接入。

**具体产出**：
- 一个 Python 库（`src/edas/`），提供 Event、Projection、Action、Rule、Scheduler、Context 六大抽象
- 每种模式 = 一份 YAML 配置 + 若干 Python 组件类（Projection / Rule / Provider）
- 现有 GMARA 行为 100% 向后兼容（ClaimGraph 变成 ClaimGraphProjection，行为不变）

### 1.3 这不是什么

| 它是 | 它不是 |
|------|--------|
| 一个**开发框架**——你需要写 Python 来接入新模式 | 一个"写 YAML 就能跑"的无代码平台 |
| 一个**数据层抽象**（Event Sourcing）——解决"状态怎么存" | 一个执行模型变革——Agent 仍然是被调度器唤醒的 |
| 一个**组件注册表**——Projection / Rule / Provider 可插拔 | 一个微服务架构——所有组件在同一个进程里 |

---

## 二、设计原则

### 2.1 继承自 GMARA 的三条铁律

| 铁律 | 含义 | 在 EDAS 中的体现 |
|------|------|-----------------|
| **代码优先于 Prompt** | 结构性不变量由确定性代码维护，LLM 只填内容 | Rule 是 Python 代码，不是 prompt 里的"请不要做 X" |
| **引力优于碰撞** | 不硬拒，通过博弈自然淘汰弱主张 | Scheduler 用优先级排序，不用"禁止发言" |
| **信息不对称** | 每个 Agent 获得个性化上下文视图 | VisibilityMiddleware + ContextAssembler 按 Agent 过滤 |

### 2.2 EDAS 新增原则

| 原则 | 含义 | 为什么重要 |
|------|------|-----------|
| **事件即事实** | EventStream 是唯一数据源，所有状态（ClaimGraph、积分、物品栏）都是从事件流"投影"出来的 | 状态可重放、可审计、可时间旅行 |
| **动作即行为** | Agent 输出是离散的 Action（propose_thesis / search_room / move_to），不只是自由文本 | 结构化输出让系统能验证、能冲突检测 |
| **可见性即安全** | 事件级 `visible_to` 标签是系统底层属性 | 不靠 prompt "请你假装不知道"，而是系统根本不给你看 |
| **模式即配置** | 模式 = 动作集 + 规则集 + 投影集 + 上下文提供器集 | 新模式 = 新的组件组合，而非重写编排器 |

### 2.3 与 v1 设计的关键区别

v1 设计有几个隐含的假设被证明是有问题的。v2 做了以下修正：

| v1 的假设 | v2 的修正 |
|-----------|----------|
| LLM 生成 Action → RuleEngine 验证 → 不合法就驳回重试 | **先过滤可用动作** → LLM 只从合法动作中选择 → 无需重试 |
| ConsistencyChecker 用关键词匹配检查 Thought-Action 一致性 | **废弃关键词检查**，改为 Function Calling 强 schema 约束 + 可选的轻量校验 |
| EventStream 无快照，靠 MemoryProjection 压缩 | **新增 Snapshot 机制**，Projection 定期保存状态快照，避免长会话回放爆炸 |
| ContextAssembler 按 token budget 一刀切截断 | **优雅降级**：Provider 接收 max_tokens 参数，自行决定如何裁剪输出 |
| YAML 配置能定义完整模式 | **明确 YAML = 接线图**，组件本身仍需 Python 实现 |
| MemoryProjection 用 LLM 压缩但不固化 | **压缩结果写入 EventStream** 作为 MemoryCompressedEvent，保持回放确定性 |
| Projection.get_state() 返回裸 dict | **返回类型化 BaseModel**，Provider/Rule 通过类型安全的接口读取状态 |
| 可见性标签在查询时动态求值 | **生成时即时扁平化**，Event 存绝对 ID 列表，不存模板 |
| LLM 超时/报错降级为 idle | **区分主动 idle 和系统异常**，超时注入 SystemEvent(agent_timeout) 而非 ActionEvent(idle) |

---

## 三、架构总览

### 3.1 一张图看懂全貌

```
┌─────────────────────────────────────────────────────────────────┐
│                         Agent Runtime                            │
│                                                                  │
│  ① ContextAssembler 组装个性化上下文                               │
│  ② ActionSpace 过滤出合法动作列表（前置过滤，非事后驳回）             │
│  ③ LLM 从合法动作中选择一个 + 填充参数（Function Calling）          │
│  ④ Event 生成 → append 到 EventStream                            │
│  ⑤ 所有 Projection 更新                                          │
│  ⑥ Scheduler 计算下一位发言者                                      │
│                                                                  │
└───────┬──────────────────────────────────────┬───────────────────┘
        │                                      │
        ▼                                      ▼
┌───────────────────────┐            ┌─────────────────────────────┐
│    Action Layer        │            │    Context Layer             │
│                        │            │                              │
│  ActionSpace           │            │  ContextAssembler            │
│  定义模式的全部动作      │            │  从 Provider 注册表组装上下文   │
│  + 前置条件 + Rule      │            │                              │
│    统一过滤（单一入口）  │            │  Providers:                  │
│                        │            │  ┌─────────────────────────┐ │
│  Scheduler             │            │  │ inject(id, state, budget)│ │
│  柔性优先级排序          │            │  │ 预算充足 → 完整输出       │ │
│                        │            │  │ 预算紧张 → 优雅降级       │ │
│                        │            │  │ 实在放不下 → 跳过        │ │
│                        │            │  │                          │ │
│                        │            │  │ SoulProvider             │ │
│                        │            │  │ TopologyProvider         │ │
│                        │            │  │ InventoryProvider        │ │
│                        │            │  │ MemoryProvider ...       │ │
│                        │            │  └─────────────────────────┘ │
└───────────┬────────────┘            └──────────────┬──────────────┘
            │                                        │
            ▼                                        ▼
┌─────────────────────────────────────────────────────────────────┐
│                      Projection Layer                             │
│  从 EventStream 物化出的只读状态视图                                │
│                                                                   │
│  ClaimGraphProjection │ ScoreBoardProjection │ GameStateProjection │
│  TopicCoverageProjection │ StoryCanvasProjection │ MemoryProjection │
│  ...                                                              │
│                                                                   │
│  每个 Projection 可保存 Snapshot（快照），避免长会话回放开销           │
└──────────────────────────────┬──────────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────────┐
│                       Event Stream                                │
│  唯一数据源 · append-only · immutable · 每条事件带 visible_to 标签  │
│                                                                   │
│  SpeechEvent │ ActionEvent │ PhaseTransition │ SystemEvent        │
└─────────────────────────────────────────────────────────────────┘
```

### 3.2 数据流：一次 Agent 发言的完整旅程

用"剧本杀中 Agent A 搜查书房"的例子走一遍：

```
Step 1 — 上下文组装
  ContextAssembler 从各 Provider 收集 Agent A 能看到的信息：
    SoulProvider        → "你是民国时期的外交官，性格谨慎..."
    RoomStateProvider   → "你现在在书房。书房有：书架、壁炉、写字台"
    InventoryProvider   → "你身上有：一把旧钥匙、一张照片"
    PublicClueProvider  → "公开线索：书房的壁炉里有烧过的纸灰"
    MemoryProvider      → "3 轮前你和 B 在客厅争论过不在场证明"
  组装时自动过滤 visible_to 不包含 Agent A 的事件。

Step 2 — 合法动作过滤（前置，非事后）
  ActionSpace.get_available(agent_id="A", state=current_state, rules=active_rules) 返回：
    ✅ speak          — 任何时候可用
    ✅ whisper        — 房间内有其他人
    ✅ search_room    — 当前在书房
    ❌ show_evidence  — 前置条件：身上必须有证据（当前没有"证据"类物品）
    ❌ move_to        — 前置条件：本回合已执行过移动
    ❌ accuse         — 前置条件：必须持有 ≥1 个关键线索
    ✅ idle           — 兜底，永远可用

  最终传给 LLM 的动作列表 = [speak, whisper, search_room, idle]

Step 3 — LLM 选择动作
  通过 Function Calling，LLM 在 4 个合法动作中选择：
    → search_room(target="书架")

Step 4 — 生成事件
  ActionEvent:
    type = "search_room"
    agent_id = "A"
    payload = {target: "书架", result: "发现一本日记，最后一页被撕掉"}
    visible_to = ["A"]  // 只有 A 看到搜索结果

Step 5 — 投影更新
  GameStateProjection.on_event(event) → 更新 A 的背包：+日记残页
  SuspicionTrackerProjection.on_event(event) → 如果 B 有"偷日记"的秘密，B 的嫌疑度 +0.1

Step 6 — 调度
  SuspicionScheduler 计算下一位发言者优先级
```

### 3.3 关键设计决策说明

**Q：为什么保留中心化 Scheduler？**

不同模式对"谁下一个说话"的需求完全不同：
- 沙龙：谁被挑战最多、谁沉默最久 → PressureScheduler
- 访问：严格交替 → RoundRobinScheduler
- 剧本杀：谁嫌疑最高、谁持有关键信息 → SuspicionScheduler

Scheduler 是"优先级计算器"，不是"独裁者"。它输出排序建议，但 Agent 可以通过"紧急发言"机制插入（V2 特性）。

**Q：Event Sourcing 和 Scheduler 冲突吗？**

不冲突。它们解决不同层面的问题：
- Event Sourcing 是**数据层**——"发生了什么"怎么存储
- Scheduler 是**控制层**——"谁下一个"怎么决定

两者可以独立替换。你可以换一个 Scheduler 策略而不动 Event 层，反之亦然。

**Q：为什么不改成 Actor 模型（Agent 自主订阅事件、自主决定行动）？**

Actor 模型在理论上更优雅，但会丧失：
- **可预测的轮次控制**（沙龙/访谈需要可控节奏）
- **确定性测试**（相同输入 → 相同输出序列）
- **模式配置化**（Scheduler 策略可插拔）

建议作为 V2 的可选"自主模式"，不替代当前设计。

---

## 四、六大核心模块详解

### 4.1 EventStream — 事件流

#### 它是什么

系统的"黑匣子"。所有发生过的事情都以不可变事件的形式追加到这里。
Projection（状态视图）从这里读取事件、构建当前状态。

#### 核心接口

```python
@dataclass
class Event:
    id: str                          # 全局唯一 ID
    round: int                       # 第几轮
    agent_id: str                    # 谁触发的（系统事件为 "__system__"）
    type: str                        # 事件类型，如 "speech", "search_room", "phase_change"
    payload: dict                    # 事件数据，结构由 type 决定
    visible_to: list[str]            # 可见性标签 ["*"] = 所有人可见
    timestamp: str                   # ISO 8601

class EventStream:
    """append-only 事件日志。"""

    def append(self, event: Event) -> None:
        """追加一条事件。所有已注册的 Projection 会被通知。"""

    def query(self, filter: EventFilter) -> list[Event]:
        """按条件查询历史事件。"""

    def subscribe(self, projection: 'Projection') -> None:
        """注册一个 Projection，新事件到来时自动通知。"""

    def save_snapshot(self, projection_id: str, state: dict) -> None:
        """保存某个 Projection 的状态快照。"""

    def load_snapshot(self, projection_id: str) -> dict | None:
        """加载最近一次快照。"""
```

#### 设计要点

| 要点 | 说明 |
|------|------|
| **append-only** | 事件只能追加，不能修改、不能删除。这是 Event Sourcing 的核心约束 |
| **visible_to 标签** | 每条事件自带可见性。`["*"]` = 全员可见，`["A", "B"]` = 仅 A 和 B 可见 |
| **Projection 订阅** | 新事件 append 后，自动推送给所有已注册的 Projection，不用轮询 |
| **Snapshot** | 每 N 轮自动保存 Projection 的状态快照。重启时从快照 + 后续事件恢复，不用从头回放 |

#### Snapshot 机制详解

Event Sourcing 的经典问题：会话 200+ 轮时，Projection 需要回放 200+ 条事件才能恢复状态。

**解法**：每 20 轮自动触发一次 Snapshot，保存所有 Projection 的当前状态。

```
事件: [1] [2] ... [20] [21] [22] ... [40] [41] ...
                       ↑ 快照①              ↑ 快照②
                       │                     │
恢复时: 从快照②开始，只回放 [41] 以后的事件
```

**Snapshot 与 MemoryProjection 的区别**：
- Snapshot = 状态的**精确副本**，用于快速恢复，不丢信息
- MemoryProjection = 历史的**有损压缩**，用于节省 token，丢细节保摘要
- 两者独立运作，互不干扰

**MemoryProjection 压缩的确定性保证**：
MemoryProjection 使用 LLM 做压缩（非确定性）。如果系统崩溃后从 EventStream 重放，重新调用 LLM 会产生不同的摘要，破坏 Event Sourcing 的确定性。
**解法**：压缩结果必须作为 `memory_compressed` 事件写入 EventStream 固化。回放时 MemoryProjection 只读取已固化的压缩事件，不再调用 LLM。这样 `State = f(Events)` 的确定性得以保持。

#### 事件类型示例

| type | payload 示例 | 适用模式 | 说明 |
|------|-------------|---------|------|
| `speech` | `{content: "我认为...", speech_type: "thesis"}` | 所有 | Agent 主动发言 |
| `action` | `{action_type: "search_room", target: "书架", result: "发现日记"}` | 所有 | Agent 执行动作 |
| `idle` | `{}` | 所有 | Agent **主动选择**不行动（有游戏语义） |
| `agent_timeout` | `{reason: "LLM 超时"}` | 所有 | **系统异常**跳过（无游戏语义，下游不解读为"沉默"） |
| `memory_compressed` | `{layer: 2, range: [11,15], summary: "B 提出量子力学反驳..."}` | 所有 | LLM 压缩结果固化，保持回放确定性 |
| `phase_change` | `{from: "opening", to: "cross_exam"}` | Debate | 环节切换 |
| `score_update` | `{team: "A", delta: +2, reason: "有效反驳"}` | Debate | 得分变化 |
| `system_command` | `{command: "pause"}` | 所有 | 系统级指令 |

**idle vs agent_timeout 的区别**：
- `idle` = Agent 的 LLM 正常返回，但选择了"不行动"。在剧本杀中可被解读为"做贼心虚"。
- `agent_timeout` = LLM 超时/报错/被限流，系统被迫跳过。下游 Agent 知道这是技术问题，不影响博弈判断。

---

### 4.2 Projection — 投影

#### 它是什么

从 EventStream 中"物化"出来的**只读状态视图**。
每个 Projection 负责一种状态：ClaimGraph、积分板、物品栏、故事画布……

类比：EventStream 是银行流水，Projection 是你的账户余额。
流水不可改，余额从流水算出来。

#### 核心接口

```python
class Projection(ABC):
    """投影基类。每个模式注册自己需要的 Projection。"""

    @abstractmethod
    def on_event(self, event: Event) -> None:
        """收到一条新事件时调用。在这里更新内部状态。"""

    @abstractmethod
    def get_state(self) -> BaseModel:
        """返回当前状态的类型化快照（供 ContextAssembler 和 Rule 使用）。

        返回值必须是 Pydantic BaseModel 子类，而非裸 dict。
        这保证了 Provider/Rule 读取状态时有类型检查，Projection 改内部结构时 mypy 会报错。
        """

    @abstractmethod
    def reset(self) -> None:
        """清空状态（用于测试或会话重启）。"""

    def save_snapshot(self) -> dict:
        """序列化当前状态（用于 Snapshot 持久化）。默认调用 get_state().model_dump()。"""

    def load_snapshot(self, data: dict) -> None:
        """从快照恢复状态。子类可覆盖以优化反序列化。"""
```

#### 为什么返回 BaseModel 而非裸 dict

```python
# ❌ 裸 dict：隐式依赖，改了 Projection 内部结构，Provider 静默崩溃
state = projection.get_state()
nodes = state["claim_graph"]["nodes"]  # KeyError 风险，无 IDE 提示

# ✅ 类型化 Model：显式契约，改了结构 mypy 立刻报错
class ClaimGraphState(BaseModel):
    nodes: list[ClaimNode]
    edges: list[ClaimEdge]
    focus_question: str | None = None

state: ClaimGraphState = projection.get_state()
nodes = state.nodes  # 类型安全，IDE 自动补全
```

#### 内置 Projection 一览

| Projection | 维护什么状态 | 谁读它 | 适用模式 |
|------------|-------------|--------|---------|
| **ClaimGraphProjection** | 论点拓扑图（论点 → 挑战 → 支持） | TopologyProvider, Scheduler | Salon, Debate |
| **ScoreBoardProjection** | 双方得分 | ScoreBoardProvider | Debate |
| **TopicCoverageProjection** | 话题覆盖百分比 | TopicMapProvider | Interview |
| **GameStateProjection** | 房间/物品/角色位置/生死状态 | RoomStateProvider, InventoryProvider, Rule | Murder Mystery |
| **SuspicionTrackerProjection** | 每个角色的嫌疑度 | SuspicionScheduler | Murder Mystery |
| **StoryCanvasProjection** | 故事元素图（角色/地点/事件的关系） | StoryCanvasProvider | Creative |
| **MemoryProjection** | 三层记忆压缩（全局弧 → Episode → 近期原始事件） | MemoryProvider | 所有 |

#### 一个 Projection 的内部实现示例

以 `GameStateProjection`（剧本杀）为例：

```python
# 类型化的状态模型（Provider 和 Rule 通过这些类型读取状态）
class RoomState(BaseModel):
    name: str
    description: str
    searchable_slots: list[str]
    searched_slots: list[str]

class CharacterState(BaseModel):
    room: str | None
    inventory: list[str]
    alive: bool

class GameState(BaseModel):
    rooms: dict[str, RoomState]
    characters: dict[str, CharacterState]
    clues_found: list[str]

class GameStateProjection(Projection):
    """维护剧本杀的房间、物品、角色状态。"""

    def __init__(self):
        self.rooms: dict[str, Room] = {}
        self.characters: dict[str, Character] = {}
        self.clues_found: list[Clue] = []

    def on_event(self, event: Event) -> None:
        if event.type == "action" and event.payload["action_type"] == "move_to":
            char = self.characters[event.agent_id]
            char.room = event.payload["to"]

        elif event.type == "action" and event.payload["action_type"] == "search_room":
            room = self.rooms[event.payload["target"]]
            found = room.search(event.payload.get("slot"))
            if found:
                self.clues_found.append(found)

        elif event.type == "action" and event.payload["action_type"] == "kill":
            victim = self.characters[event.payload["victim"]]
            victim.alive = False

    def get_state(self) -> GameState:
        """返回类型化状态，Provider/Rule 通过 GameState 的字段访问数据。"""
        return GameState(
            rooms={name: r.to_state() for name, r in self.rooms.items()},
            characters={aid: c.to_state() for aid, c in self.characters.items()},
            clues_found=[c.name for c in self.clues_found],
        )
```

#### 关键设计：Projection 只读

Projection 暴露给外部的只有 `get_state()`，返回的是**数据副本**，不是内部引用。
Rule 和 Provider 不能直接修改 Projection 的状态——状态变更只能通过 Event。

这保证了：**所有状态变更都有迹可循**。

---

### 4.3 ActionSpace — 动作空间

#### 它是什么

定义一个模式中 Agent **可以做的所有事情**。

类比：桌游的规则书里"你的回合可以做以下操作：移动 / 攻击 / 使用道具 / 跳过"。

#### 为什么用"前置过滤"而非"事后驳回"

v1 设计的流程：
```
LLM 从全部动作中选 → RuleEngine 检查 → 不合法 → 驳回 → LLM 重选（浪费 token + 延迟）
```

v2 的流程：
```
ActionSpace 先算出合法动作列表 → LLM 只从合法动作中选 → 永远合法，无需重试
```

**好处**：
- 省 token（不生成无效输出）
- 省延迟（不重试）
- 更可靠（LLM 不可能选到非法动作）

#### 核心接口

```python
@dataclass
class ActionDef:
    """一个动作的定义。"""
    type: str                         # 动作标识，如 "search_room"
    description: str                  # 给 LLM 看的自然语言描述
    params_schema: dict               # JSON Schema，定义参数结构
    preconditions: list[Precondition] # 前置条件列表

@dataclass
class Precondition:
    """一个前置条件。"""
    check: Callable[[str, dict], bool]  # (agent_id, state) -> 是否满足
    reason: str                         # 不满足时的说明（给调试用，不给 LLM 看）

class ActionSpace:
    """动作空间管理器。对外只暴露一个入口：get_available()。"""

    def __init__(self, actions: list[ActionDef], rules: list[Rule]):
        self.actions = actions
        self.rules = rules  # Rule 在内部串联，调用者无需感知

    def get_available(self, agent_id: str, state: dict) -> list[ActionDef]:
        """唯一入口。返回当前 agent 可执行的合法动作列表。

        内部自动串联 Precondition 和 Rule，调用者不需要区分两层：
        1. 检查每个动作的 preconditions（能力检查）
        2. 检查每条 Rule 是否 block 该动作（合规检查）
        3. 始终保留 "idle" 作为兜底
        """

    def to_llm_schema(self, available: list[ActionDef]) -> dict:
        """将合法动作列表转换为 Function Calling 的 JSON Schema。
        LLM 只能在这个 schema 内选择，从根源上杜绝非法动作。"""
```

**对外接口简化**：调用者只需要 `action_space.get_available(agent_id, state)`，不需要知道 Precondition 和 Rule 是分开的两层。内部串联逻辑对调用者透明。

#### 各模式的动作集

| 模式 | 动作 | 说明 |
|------|------|------|
| **Salon** | `propose_thesis` `rebuttal` `extend` `concede` `ignore` `idle` | 纯论证动作，无物理动作 |
| **Interview** | `ask` `answer` `redirect` `summarize` `idle` | 严格问答结构 |
| **Debate** | `state_argument` `cross_examine` `rebuttal` `summarize` `idle` | 结构化环节 |
| **Creative** | `propose_element` `modify_element` `approve` `reject` `connect` `idle` | 协作创作 |
| **Murder Mystery** | `speak` `whisper` `search_room` `show_evidence` `hide_evidence` `move_to` `accuse` `idle` | 含物理动作 + 信息战 |

#### 前置条件示例

以剧本杀的 `search_room` 为例：

```python
ActionDef(
    type="search_room",
    description="搜索当前房间的指定位置，可能发现线索",
    params_schema={
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "搜索目标，如 '书架'、'壁炉'、'写字台抽屉'"
            }
        },
        "required": ["target"]
    },
    preconditions=[
        Precondition(
            check=lambda aid, state: state["characters"][aid]["alive"],
            reason="死亡角色不能行动"
        ),
        Precondition(
            check=lambda aid, state: state["characters"][aid]["room"] is not None,
            reason="角色必须在某个房间内"
        ),
    ]
)
```

#### 动态掩码的工作方式

```
全部动作定义（注册时写死）
  │
  ▼
前置条件过滤（基于当前 Projection 状态）
  │  ❌ search_room → 角色已死亡
  │  ❌ move_to     → 本回合已移动过
  │  ✅ speak       → 无前置条件
  │  ✅ whisper     → 房间内有其他人
  │  ✅ idle        → 兜底
  ▼
Rule 过滤（模式硬性约束）
  │  ❌ whisper → SilenceRule：本轮禁止私聊
  │  ✅ speak
  │  ✅ idle
  ▼
传给 LLM 的 Function Calling Schema = [speak, idle]
```

**关键**：LLM 看到的 schema 里只有 `speak` 和 `idle`，它**不可能**选到 `whisper` 或 `search_room`。

---

### 4.4 RuleEngine — 规则引擎

#### 它是什么

模式的"硬性约束"，用 Python 代码表达。RuleEngine 是 ActionSpace 的**内部组件**，对外不直接暴露。

和 Precondition 的区别：Precondition 是"你有没有这个能力"（如"角色是否存活"），Rule 是"这个场景下允不允许"（如"开场环节只能做 state_argument"）。
但对调用者来说，**两者统一在 `ActionSpace.get_available()` 中串联**，无需区分。

#### 核心接口

```python
class Rule(ABC):
    """一条硬性规则。"""

    @abstractmethod
    def blocks(self, action: ActionDef, agent_id: str, state: dict) -> bool:
        """这条规则是否拦截该动作。"""

    @abstractmethod
    def reason(self) -> str:
        """拦截原因（给调试日志用）。"""

class RuleEngine:
    """规则引擎。管理一组 Rule，提供验证接口。"""

    def __init__(self, rules: list[Rule]):
        self.rules = rules

    def get_blocked_actions(
        self, agent_id: str, state: dict, all_actions: list[ActionDef]
    ) -> set[str]:
        """返回被拦截的动作类型集合。ActionSpace 用这个来过滤。"""
        blocked = set()
        for action in all_actions:
            for rule in self.rules:
                if rule.blocks(action, agent_id, state):
                    blocked.add(action.type)
                    break  # 一条规则拦截就够了
        return blocked
```

#### 内置规则

| 规则 | 做什么 | 适用模式 |
|------|--------|---------|
| **SilenceRule** | 沉默 ≥3 轮的 Agent 强制只能选 speak 或 idle | 所有 |
| **DeadManCannotSpeakRule** | 死亡角色不能执行任何动作（除 idle） | Murder Mystery |
| **CanOnlySearchCurrentRoomRule** | search_room 的 target 必须是当前房间内的位置 | Murder Mystery |
| **StrictAlternatingRule** | 严格轮流：记者问 → 访客答 → 记者问 | Interview |
| **PhaseActionRestrictionRule** | 环节限制：开场陈词阶段只能 state_argument | Debate |
| **MaxActionsPerRoundRule** | 每轮最多执行 N 个动作 | Murder Mystery |

#### Rule vs Precondition 的边界

| 维度 | Precondition（在 ActionSpace 里） | Rule（在 RuleEngine 里） |
|------|----------------------------------|------------------------|
| **性质** | 能力检查："你能不能做" | 合规检查："当前场景允不允许做" |
| **变化频率** | 很少变（角色死了就不会复活） | 可能每轮变（环节切换、临时禁令） |
| **跨模式复用** | 高（"角色存活"通用） | 低（"严格轮流"只适用于访谈） |
| **例子** | "身上必须有证据才能 accuse" | "开场环节只能做 state_argument" |

---

### 4.5 Scheduler — 调度器

#### 它是什么

回答"下一个谁说话"的问题。
不同模式有不同的调度策略，Scheduler 是可插拔的策略接口。

#### 核心接口

```python
@dataclass
class PriorityResult:
    """调度结果。"""
    ranked_ids: list[str]          # 按优先级排序的 Agent ID
    scores: dict[str, float]       # 每个 Agent 的分数（用于调试/可视化）
    skip_ids: list[str]            # 本轮跳过的 Agent（无合法动作）

class Scheduler(ABC):
    """调度器基类。"""

    @abstractmethod
    def compute_priority(
        self, agents: list[str], state: dict, projections: dict
    ) -> PriorityResult:
        """计算本轮所有 Agent 的发言优先级。"""

    @abstractmethod
    def should_continue(self, state: dict, projections: dict) -> bool:
        """讨论是否应该继续。"""

    def preflight_check(self, agent_id: str, state: dict, action_space: 'ActionSpace') -> bool:
        """预检：该 Agent 是否有 >0 个合法动作？没有就跳过。"""
        available = action_space.get_available(agent_id, state, rules=[])
        return len(available) > 1  # >1 是因为 idle 永远在
```

#### 内置调度器

| 调度器 | 策略 | 计算逻辑 | 适用模式 |
|--------|------|---------|---------|
| **PressureScheduler** | 压力驱动 | 未回应挑战数 × 0.4 + 沉默轮次 × 0.3 + 被提及次数 × 0.2 + 随机扰动 × 0.1 | Salon |
| **RoundRobinScheduler** | 固定轮流 | 严格按 Agent 列表顺序 | Interview |
| **PhaseScheduler** | 环节控制 | 环节内轮流，裁判控制环节切换 | Debate |
| **ContributionScheduler** | 贡献度驱动 | 创作贡献度 + 空缺领域优先 | Creative |
| **SuspicionScheduler** | 嫌疑驱动 | 嫌疑度 × 0.4 + 信息持有量 × 0.3 + 沉默轮次 × 0.2 + 随机 × 0.1 | Murder Mystery |

#### Scheduler 的定位：建议者，非独裁者

Scheduler 输出的是**优先级排序**，不是"命令"。

运行时的决策流程：
```
Scheduler.compute_priority() → 排序列表
  │
  ▼
取排名第一的 Agent → AgentRuntime 执行
  │
  ▼
如果 Agent 执行 idle（选择不发言）→ 取排名第二的 Agent
  │
  ▼
如果所有 Agent 都 skip → 轮次结束
```

**V2 扩展**（不在当前范围）：可以加"紧急发言"机制——Agent 收到特定事件时可以打断队列。
这需要把 Scheduler 从"计算一次排序"改成"支持动态插入"，复杂度较高，留到后面。

---

### 4.6 ContextAssembler — 上下文组装器

#### 它是什么

为每个 Agent 组装**个性化的 prompt 上下文**。
不同 Agent 看到不同的信息（信息不对称），由 `visible_to` 标签 + Provider 注册表共同决定。

#### 核心接口

```python
class ContextProvider(ABC):
    """上下文提供器基类。每个 Provider 负责一块信息。"""

    @abstractmethod
    def inject(self, agent_id: str, state: dict, max_tokens: int) -> str | None:
        """为指定 Agent 生成上下文文本。

        Args:
            agent_id: 目标 Agent
            state: 当前状态（Projection.get_state() 的聚合）
            max_tokens: 本 Provider 可用的最大 token 数

        Returns:
            上下文文本，或 None 表示不注入。

        优雅降级：Provider 自行决定如何在 token 限制内输出最有价值的信息。
        - 预算充足 → 完整输出
        - 预算紧张 → 裁剪到核心信息（如只返回 1 度节点）
        - 实在放不下 → 返回 None
        """

    @property
    def priority(self) -> int:
        """优先级。数字越小越优先注入。"""
        return 0

class ContextAssembler:
    """上下文组装器。"""

    def __init__(self):
        self.providers: list[ContextProvider] = []

    def register(self, provider: ContextProvider) -> None:
        """注册一个 Provider。"""

    def assemble(self, agent_id: str, state: dict, token_budget: int) -> str:
        """组装上下文。

        算法：
        1. 按 priority 排序所有 Provider
        2. 计算每个 Provider 的 token 分额（按优先级加权）
        3. 调用 provider.inject(agent_id, state, max_tokens=分额)
        4. Provider 自行决定输出多少（优雅降级）
        5. 拼接所有 Provider 的输出
        """
```

#### 优雅降级示例

以 TopologyProvider 为例，同一个 Provider 根据 token 预算自动调整输出精度：

```python
class TopologyProvider(ContextProvider):
    priority = 20

    def inject(self, agent_id: str, state: dict, max_tokens: int) -> str | None:
        graph = state.claim_graph  # 类型化接口，非裸 dict

        # 优先级 1：完整图谱
        full = self._format_full(graph)
        if estimate_tokens(full) <= max_tokens:
            return full

        # 优先级 2：只返回与 agent_id 直接相关的 1 度节点
        local = self._format_local(graph, agent_id, depth=1)
        if estimate_tokens(local) <= max_tokens:
            return local

        # 优先级 3：只返回节点 ID 列表
        ids = self._format_ids_only(graph)
        if estimate_tokens(ids) <= max_tokens:
            return ids

        # 实在放不下
        return None
```

**好处**：Agent 永远能看到最关键的信息（至少是 ID 列表），不会因为差 10 个 token 就变成"瞎子"。

#### Provider 一览

| Provider | 注入什么 | 降级策略 | priority | 适用模式 |
|----------|---------|---------|----------|---------|
| **SystemRuleProvider** | 系统规则 + 行为准则 | 从尾部截断文本 | 0 | 所有 |
| **SoulProvider** | Agent 人格 + 策略模块 | 从尾部截断文本 | 10 | 所有 |
| **TopologyProvider** | ClaimGraph 拓扑摘要 | 完整图谱 → 1 度节点 → ID 列表 → 跳过 | 20 | Salon, Debate |
| **InventoryProvider** | 身上物品列表 | 完整列表 → 精简列表 → 跳过 | 25 | Murder Mystery |
| **RoomStateProvider** | 当前房间描述 | 完整描述 → 精简描述 → 跳过 | 20 | Murder Mystery |
| **SecretProvider** | 角色秘密 | 必须完整（跳过而非截断） | 10 | Murder Mystery |
| **PublicClueProvider** | 公开线索板 | 从尾部截断 | 30 | Murder Mystery |
| **PressureProvider** | 未回应的挑战 | 只保留最紧急的 1 条 | 30 | Salon |
| **ScoreBoardProvider** | 双方得分 | 必须完整（数据量小） | 25 | Debate |
| **EmptySlotProvider** | 创作空缺提示 | 只保留最关键的空缺 | 30 | Creative |
| **MemoryProvider** | 三层记忆摘要 | Layer 1 → Layer 1+2 → 全部 | 40 | 所有 |

**每个 Provider 自己决定降级策略**，ContextAssembler 不做截断——它只把 token 预算分给各 Provider，Provider 自行裁剪。

---

## 五、AgentRuntime — Agent 执行时

### 5.1 它是什么

把六大模块串起来的**执行引擎**。
每个 Agent 的一次发言，都走一遍 AgentRuntime 的标准流程。

### 5.2 执行流程（v2 修正版）

```
┌─────────────────────────────────────────────────────────────────┐
│                    AgentRuntime.execute(agent_id)                 │
│                                                                   │
│  Step 1  ContextAssembler 组装个性化上下文                         │
│          ├── 调用所有已注册 Provider                               │
│          ├── 按 visible_to 过滤不可见事件                          │
│          ├── 可折叠文本按 budget 截断，不可妥协结构整体保留/跳过     │
│          └── 输出：一段完整的 prompt 文本                          │
│                                                                   │
│  Step 2  ActionSpace.get_available() 获取合法动作列表              │
│          ├── 检查每个动作的 preconditions                          │
│          ├── 检查 RuleEngine 的拦截规则                            │
│          └── 输出：[speak, whisper, idle] 等合法动作子集            │
│                                                                   │
│  Step 3  ActionSpace.to_llm_schema() 生成 Function Calling Schema │
│          └── LLM 只能在这个 schema 内选择动作                      │
│                                                                   │
│  Step 4  LLM 通过 Function Calling 输出 Action                    │
│          ├── 选择动作类型：如 search_room                          │
│          └── 填充参数：如 {target: "书架"}                         │
│                                                                   │
│  Step 5  生成 Event，append 到 EventStream                        │
│          ├── Event.type = 动作类型                                 │
│          ├── Event.payload = 动作参数 + 执行结果                   │
│          └── Event.visible_to = 由动作定义决定                     │
│                                                                   │
│  Step 6  所有 Projection.on_event() 更新状态                      │
│          └── 如有必要，触发 Snapshot                               │
│                                                                   │
│  Step 7  Scheduler.compute_priority() 计算下一位发言者             │
│          └── 返回 PriorityResult，运行时取排名第一的 Agent          │
│                                                                   │
└─────────────────────────────────────────────────────────────────┘
```

### 5.3 v1 vs v2 的流程对比

```
v1（事后驳回）：
  Context → LLM 从全部动作中选 → ConsistencyChecker 关键词检查
  → RuleEngine 验证 → 不合法！驳回！→ 重新 LLM → 又不合法！→ 再重试
  → 最终兜底 idle

v2（前置过滤）：
  Context → ActionSpace 过滤出合法动作 → LLM 从合法动作中选
  → 合法（不可能不合法）→ 生成 Event → 完成
```

**省掉了什么**：
- ~~ConsistencyChecker 的关键词检查~~（误判率高，价值低）
- ~~RuleEngine 事后验证~~（已前置到 ActionSpace）
- ~~最多 2 次重试~~（从源头杜绝非法动作，不需要重试）

### 5.4 错误处理

虽然前置过滤从源头杜绝了非法动作，但仍需处理以下异常：

| 异常 | 处理方式 | 注入的事件 |
|------|---------|-----------|
| LLM 输出的参数不符合 schema | Function Calling 自带 schema 验证，不通过则让 LLM 重新填充参数（只重试参数，不重选动作） | — |
| LLM 超时 / 返回空 / API 报错 | 注入 `SystemEvent(type="agent_timeout")`，记录 warning | `agent_timeout`（无游戏语义） |
| LLM 正常返回，但 Agent 选择了 idle | 注入 `ActionEvent(type="idle")` | `idle`（有游戏语义） |
| 所有合法动作都是 idle | 跳过该 Agent，Scheduler 取下一位 | — |
| Projection.on_event() 抛异常 | 捕获、记录 error，不影响 EventStream（事件已 append，不可撤回） | — |

**为什么区分 idle 和 agent_timeout**：
在剧本杀中，关键时候"沉默"是有语义的（做贼心虚）。如果 Agent 因为 LLM 超时而被跳过，下游 Agent 看到 `idle` 事件会误以为他"主动选择沉默"，从而错误地影响博弈判断。`agent_timeout` 事件让下游知道这是技术问题，不影响游戏逻辑。

### 5.5 与现有代码的桥接

当前系统的核心循环在 `Orchestrator.run()` → `DialogueModeStrategy.execute_round()`。
迁移到 EDAS 后的对应关系：

| 当前模块 | EDAS 对应 | 变化 |
|---------|----------|------|
| `Orchestrator` | `AgentRuntime` + 运行时主循环 | 编排器变薄，核心逻辑分散到模块 |
| `DialogueModeStrategy` | YAML 配置 + Scheduler | 策略类被配置文件取代 |
| `ContextManager` | `ContextAssembler` + Provider 注册表 | 固定组装逻辑 → 可插拔 Provider |
| `GraphPolicy` | `Scheduler` + `ClaimGraphProjection` | 图谱驱动逻辑拆为调度 + 投影 |
| `BaseAgent.speak()` | `AgentRuntime.execute()` | Agent 不再自己管上下文和输出 |
| `ClaimGraph`（直接操作） | `ClaimGraphProjection`（从 Event 投影） | 状态变更必须经过 Event |

---

## 六、模式配置

### 6.1 配置文件的职责边界

**YAML 负责什么**：组件的"接线"——哪些动作、哪些规则、哪些投影、哪些 Provider、怎么调度。

**YAML 不负责什么**：组件的"实现"——Projection 的 `on_event()` 逻辑、Rule 的 `blocks()` 判断、Provider 的 `inject()` 内容。这些是 Python 代码。

```
新模式接入 = 1 份 YAML 配置 + N 个 Python 组件类

  YAML: "我要用 GameStateProjection"
  Python: GameStateProjection.on_event() 具体怎么更新状态
```

### 6.2 配置示例

#### Salon（论证博弈）

```yaml
mode: salon

# 动作集
actions:
  - propose_thesis     # 提出明确立场
  - rebuttal           # 反驳他人论点
  - extend             # 在他人基础上推进
  - concede            # 承认对方有理
  - ignore             # 本轮不参与该话题
  - idle               # 完全不发言

# 硬性规则
rules:
  - silence_rule       # 沉默 ≥3 轮强制提示

# 投影（维护哪些状态视图）
projections:
  - claim_graph        # 论点拓扑图
  - memory             # 三层记忆压缩

# 调度策略
scheduler: pressure_scheduler

# 上下文提供器（按 priority 排序注入）
context_providers:
  - {provider: system_rule, priority: 0}     # 系统规则
  - {provider: soul, priority: 10}           # Agent 人格
  - {provider: topology, priority: 20}       # 论点拓扑摘要
  - {provider: pressure, priority: 30}       # 未回应挑战
  - {provider: memory, priority: 40}         # 记忆摘要

# 终止条件
termination:
  min_rounds: 10
  max_rounds: 50
  novelty_threshold: 0.2  # 新论点占比低于 20% 则终止
```

**对应的 Python 组件**：
- `ClaimGraphProjection` — 维护论点拓扑图（已有，从 GMARA 迁移）
- `SilenceRule` — 沉默检测（通用，所有模式复用）
- `PressureScheduler` — 压力调度（已有，从 GraphPolicy 迁移）
- `TopologyProvider` — 读取 ClaimGraphProjection 生成摘要
- `PressureProvider` — 读取 ClaimGraphProjection 的未回应挑战

#### Murder Mystery（剧本杀）

```yaml
mode: murder_mystery

actions:
  - speak              # 公开发言
  - whisper            # 与指定角色私聊
  - search_room        # 搜索当前房间
  - show_evidence      # 向众人展示证据
  - hide_evidence      # 隐藏身上证据
  - move_to            # 移动到另一个房间
  - accuse             # 指控凶手
  - idle               # 不行动

rules:
  - dead_man_cannot_speak        # 死人不能说话
  - can_only_search_current_room # 只能搜索当前房间
  - must_have_evidence_to_accuse # 指控必须持有证据
  - max_actions_per_round        # 每轮最多 2 个动作

projections:
  - game_state         # 房间/物品/角色状态
  - suspicion_tracker  # 嫌疑度追踪
  - clue_board         # 公开线索板
  - memory

scheduler: suspicion_scheduler

context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: character_secret, priority: 10}   # 角色秘密
  - {provider: room_state, priority: 20}          # 当前房间描述
  - {provider: inventory, priority: 25}           # 身上物品
  - {provider: public_clue, priority: 30}         # 公开线索
  - {provider: memory, priority: 40}

termination:
  trigger: vote         # 投票决定结局
  vote_after_all_clues_found: true
```

**对应的 Python 组件**：
- `GameStateProjection` — 房间/物品/角色状态（新写）
- `SuspicionTrackerProjection` — 嫌疑度计算（新写）
- `ClueBoardProjection` — 公开线索管理（新写）
- `DeadManCannotSpeakRule` — 死亡检查（新写）
- `CanOnlySearchCurrentRoomRule` — 房间约束（新写）
- `SuspicionScheduler` — 嫌疑度调度（新写）
- `CharacterSecretProvider` — 角色秘密注入（新写）
- `RoomStateProvider` — 房间描述注入（新写）
- `InventoryProvider` — 物品列表注入（新写）

#### Interview（访谈）

```yaml
mode: interview

actions:
  - ask                # 提问
  - answer             # 回答
  - redirect           # 把问题转给另一个人
  - summarize          # 阶段性总结
  - idle

rules:
  - strict_alternating_rule   # 严格轮流
  - max_rounds_per_topic      # 每个话题最多 N 轮

projections:
  - topic_coverage     # 话题覆盖度
  - memory

scheduler: round_robin_scheduler

context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topic_map, priority: 20}       # 话题地图
  - {provider: memory, priority: 30}

termination:
  coverage_threshold: 0.8  # 话题覆盖 80% 则终止
```

#### Debate Team（辩论队）

```yaml
mode: debate

actions:
  - state_argument     # 陈述论点
  - cross_examine      # 质询对方
  - rebuttal           # 反驳
  - summarize          # 总结陈词
  - idle

rules:
  - phase_action_restriction  # 环节限制可用动作
  - team_constraint           # 同队不能互相攻击
  - silence_rule

projections:
  - claim_graph
  - score_board        # 双方得分
  - memory

scheduler: phase_scheduler

context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topology, priority: 20}
  - {provider: score_board, priority: 25}
  - {provider: team_channel, priority: 30}    # 队内私聊频道
  - {provider: memory, priority: 40}

termination:
  phases: [opening, cross_exam, free_debate, closing]
```

#### Creative（情景创作）

```yaml
mode: creative

actions:
  - propose_element    # 提出新元素（角色/地点/事件）
  - modify_element     # 修改已有元素
  - approve            # 批准元素
  - reject             # 拒绝元素
  - connect            # 建立元素间关系
  - idle

rules:
  - conflict_detection_rule   # 新元素与已有元素矛盾检测
  - diversity_rule            # 元素类型多样性

projections:
  - story_canvas       # 故事元素图
  - memory

scheduler: contribution_scheduler

context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: story_canvas, priority: 20}
  - {provider: empty_slot, priority: 30}      # 创作空缺提示
  - {provider: memory, priority: 40}

termination:
  completeness_threshold: 0.8   # 故事完整度 80%
  no_unresolved_conflicts: true
```

---

## 七、VisibilityMiddleware — 可见性中间件

### 7.1 为什么需要它

当前系统的可见性靠 prompt 里写"你不知道 X"。这等于告诉小偷"请不要偷"——没用。

EDAS 把可见性做成**系统级属性**：你根本收不到你看不到的事件。

### 7.2 工作机制

```
Event 的 visible_to 字段：永远存储绝对 Agent ID 列表，不存模板。

  ["*"]              → 所有人可见（公开发言、公开动作）
  ["A"]              → 仅 Agent A 可见（搜索结果、角色秘密）
  ["A", "B"]         → A 和 B 可见（私聊、队内通讯）

过滤时机：
  1. ContextAssembler 组装上下文时 → 过滤不可见事件
  2. Projection.on_event() 处理时 → 按可见性决定是否更新该 Agent 的视图
  3. EventStream.query() 查询时 → 按调用者的身份过滤
```

### 7.3 可见性规则配置与即时扁平化

**问题**：如果 Event 存 `visible_to: ["team_civilian"]`，后来 Agent A 叛变到 `team_wolf`，查询时如何处理第 10 轮那条事件？动态求值需要维护历史时刻的队伍状态表，复杂度极高。

**解法**：在事件生成瞬间，将模板扁平化为绝对 ID 列表。Event 存储的永远是解析后的结果。

```yaml
# 配置层：声明可见性规则模板
visibility_rules:
  - event_type: "speak"
    visible_to: ["*"]

  - event_type: "search_room"
    visible_to: ["{agent_id}"]         # 仅搜索者自己

  - event_type: "whisper"
    visible_to: ["{agent_id}", "{target_id}"]  # 参与双方

  - event_type: "team_message"
    visible_to: ["team_{team_id}"]     # 队伍标签，运行时解析
```

```python
# 运行时：生成 Event 时立即扁平化
def resolve_visibility(template: list[str], payload: dict, team_state: dict) -> list[str]:
    """将可见性模板解析为绝对 ID 列表。Event 存储的是解析结果，不是模板。"""
    resolved = []
    for tag in template:
        if tag == "*":
            return ["*"]
        elif tag.startswith("team_"):
            team_id = tag[5:]
            resolved.extend(team_state.get_members(team_id))
        elif tag.startswith("{") and tag.endswith("}"):
            key = tag[1:-1]
            resolved.append(payload[key])
        else:
            resolved.append(tag)
    return list(set(resolved))  # 去重

# 使用
event = Event(
    type="team_message",
    payload={...},
    visible_to=resolve_visibility(
        ["team_{team_id}"], payload, team_state
    ),  # → ["agent_B", "agent_C", "agent_D"]（绝对 ID）
)
```

**好处**：Event 是不可变的、上下文无关的事实记录。查询时无需维护历史队伍状态。

---

## 八、MemoryProjection — 记忆压缩

### 8.1 问题

长会话（100+ 轮）的原始事件量会撑爆 LLM 的上下文窗口。

### 8.2 三层倒金字塔

```
┌─────────────────────────────────────┐
│  Layer 1: 全局弧摘要（最压缩）        │  ← 整个会话的一句话总结
│  "本次讨论从自由意志出发，经过决定论    │
│   的挑战，最终在相容论上达成初步共识"    │
├─────────────────────────────────────┤
│  Layer 2: Episode 摘要（中等压缩）     │  ← 每 K 轮压缩一次
│  "第 11-15 轮：B 提出量子力学反驳，    │
│   A 用经典力学回应，C 调和双方"        │
├─────────────────────────────────────┤
│  Layer 3: 最近原始事件（不压缩）       │  ← 最近 N 轮的完整记录
│  "第 18 轮：A 说'我认为...'，B 回应..."│
└─────────────────────────────────────┘
```

### 8.3 压缩策略

| 层 | 何时压缩 | 用什么压缩 | 保留什么 |
|----|---------|-----------|---------|
| Layer 3 → Layer 2 | 每 K 轮（默认 K=5） | 小模型（7B）或规则摘要 | 关键论点、立场变化、共识/分歧 |
| Layer 2 → Layer 1 | 每 M 轮（默认 M=20） | 小模型（7B） | 整体走向、核心结论 |

### 8.4 压缩结果必须固化为事件

MemoryProjection 使用 LLM 做压缩（非确定性）。如果系统崩溃后从 EventStream 重放，重新调用 LLM 会产生不同的摘要，破坏 `State = f(Events)` 的确定性。

**解法**：压缩结果作为 `memory_compressed` 事件写入 EventStream。

```
压缩前的 EventStream：
  [Event 1] [Event 2] ... [Event 20] [Event 21] ...

压缩后追加一个事件：
  [Event 1] ... [Event 20] [MemoryCompressedEvent: {layer:2, range:[1,20], summary:"..."}] [Event 21] ...
                                    ↑
                                    压缩结果固化为不可变事件

恢复时：
  MemoryProjection.on_event() 遇到 MemoryCompressedEvent → 直接使用其 summary，不再调用 LLM
```

**保证**：无论重放多少次，MemoryProjection 的状态都是一样的。

### 8.5 与 Snapshot 的关系

两者独立运作：

| 机制 | 目的 | 丢信息？ | 用于恢复？ |
|------|------|---------|-----------|
| **Snapshot** | 快速恢复 Projection 状态 | 不丢 | 是（从快照 + 后续事件恢复） |
| **MemoryProjection** | 节省 LLM 上下文 token | 有损压缩 | 否（用于 prompt 注入） |

---

## 九、与 GMARA 的迁移映射

### 9.1 组件对照表

| GMARA 模块 | EDAS 对应 | 迁移方式 |
|-----------|----------|---------|
| `ClaimGraph`（直接操作） | `ClaimGraphProjection`（从 Event 投影） | 封装为 Projection，所有变更通过 Event |
| `GraphPolicy` | `PressureScheduler` + `ClaimGraphProjection.get_state()` | 拆分：调度逻辑 → Scheduler，状态读取 → Projection |
| `InjectionRouter` | `ContextProvider` 注册表 | 每个注入点变成一个 Provider |
| `BaseAgent.speak()` 两阶段管道 | `AgentRuntime` 单阶段（前置过滤 + Function Calling） | 简化执行流程 |
| `ContextManager` | `ContextAssembler` + Provider | 固定逻辑 → 可插拔 |
| `SchedulingState` | `Scheduler` 接口 | 状态计算 → 策略接口 |
| `Orchestrator` | 运行时主循环 + `AgentRuntime` | 编排器变薄 |
| `DialogueModeStrategy` | YAML 配置 | 策略类 → 配置文件 |

### 9.2 迁移步骤

```
Phase 0: 定义抽象接口
  → Event, Projection, ActionDef, Rule, Scheduler, ContextProvider 基类
  → 不改现有代码，纯新增

Phase 1: Salon 迁移（验证兼容性）
  → ClaimGraph → ClaimGraphProjection（包装现有代码）
  → GraphPolicy → PressureScheduler（提取调度逻辑）
  → InjectionRouter → ContextProvider（提取注入逻辑）
  → 验证：相同 topic + 相同 soul → 行为一致

Phase 2: Interview 模式（验证泛化性）
  → 最简非对称模式，不需要 ClaimGraph
  → 验证：RoundRobinScheduler + TopicCoverageProjection 能跑通

Phase 3-5: 更多模式
  → Creative → Debate → Murder Mystery
  → 每个模式验证架构的不同侧面
```

---

## 十、实现路线图

| 阶段 | 目标 | 产出 | 预估工期 |
|------|------|------|---------|
| **Phase 0** | 抽象接口 | `src/edas/` 目录，Event/Projection/Action/Rule/Scheduler/Provider 基类 | 2-3 天 |
| **Phase 1** | Salon 迁移 | ClaimGraphProjection + PressureScheduler + 6 个 Provider，GMARA 行为回归测试通过 | 3-4 天 |
| **Phase 2** | Interview 模式 | RoundRobinScheduler + TopicCoverageProjection + StrictAlternatingRule | 2-3 天 |
| **Phase 3** | Creative 模式 | ContributionScheduler + StoryCanvasProjection + ConflictDetectionRule | 3-4 天 |
| **Phase 4** | Debate 模式 | PhaseScheduler + ScoreBoardProjection + PhaseActionRestrictionRule | 3-4 天 |
| **Phase 5** | Murder Mystery | SuspicionScheduler + GameStateProjection + SuspicionTracker + 全套剧本杀 Rule/Provider | 4-5 天 |

**Phase 0-1 是关键验证点**：如果 ClaimGraphProjection 能完全复现 GMARA 行为，说明架构设计成立。

---

## 十一、测试方案

### 11.1 单元测试

| 模块 | 测试内容 |
|------|---------|
| EventStream | append/query/subscribe 正确性，Snapshot 保存/恢复 |
| Projection | on_event 触发更新，reset 清空，get_state 返回副本 |
| ActionSpace | get_available 正确过滤，to_llm_schema 输出合法 schema |
| RuleEngine | 每条 Rule 的 blocks/reason 正确性 |
| Scheduler | priority 排序正确性，preflight_check 跳过逻辑 |
| ContextAssembler | Provider 排序/组装，可折叠截断，不可妥协保留 |
| MemoryProjection | 三层压缩触发条件，可见性过滤 |

### 11.2 集成测试

| 场景 | 验证内容 |
|------|---------|
| Salon 完整会话 | 配置加载 → 多轮对话 → ClaimGraph 物化正确 → 正常终止 |
| Interview 完整会话 | 严格交替 → 话题覆盖度达标 → 终止 |
| Murder Mystery 完整会话 | 动作执行/线索发现/投票 → 真相揭露 → 终止 |

### 11.3 回归测试

| 场景 | 验证内容 |
|------|---------|
| GMARA 行为一致性 | 相同 topic + 相同 Soul → ClaimGraph 结构与旧系统一致 |
| 已修复的逻辑漏洞 | 间接捍卫、ACTIVE→CHALLENGED 等 5 个已知 bug 不回归 |

### 11.4 压力测试

| 场景 | 参数 | 验证内容 |
|------|------|---------|
| 长会话 | 200+ 轮 | Snapshot + MemoryProjection 正常工作 |
| 多 Agent | 8+ 人 | Scheduler 无饿死 |
| 大动作空间 | 15+ 动作 | 动态掩码正确过滤，LLM 选择准确率 >90% |

---

## 十二、风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| **前置过滤导致 LLM 看不到"接近合法"的动作** | Agent 可能不知道某个动作"差一个条件就能用" | 在 prompt 中附带"当前不可用但接近可用"的动作提示 |
| **Snapshot 一致性** | Snapshot 保存时如果有事件正在处理，状态可能不一致 | Snapshot 在轮次边界触发（不在轮次中间） |
| **Projection 数量爆炸** | 每个新模式注册一堆 Projection，管理成本高 | 提供"通用 Projection 套件"（Memory + 通用计数器） |
| **Provider priority 冲突** | 两个 Provider 优先级相同，注入顺序不确定 | 强制要求 priority 唯一，启动时报错 |
| **Function Calling 兼容性** | 不是所有 LLM 都支持 Function Calling | 提供 JSON Mode 降级方案（schema 写进 prompt） |
| **Provider 降级后信息不足** | Provider 裁剪过度，Agent 缺少关键决策依据 | Provider 降级时返回降级标记（如 `[精简模式]`），让 Agent 知道信息不完整 |
| **可见性扁平化后队伍变动** | Event 存的是生成时的绝对 ID，后来加入队伍的人看不到之前的事件 | 这是**设计意图**——可见性基于事件发生时的快照，不追溯。如需"新成员看到历史"，需显式注入摘要事件 |
