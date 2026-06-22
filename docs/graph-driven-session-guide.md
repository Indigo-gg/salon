# 图谱驱动会话指南 (GMARA Architecture Guide)

> GMARA = Graph-constrained Multi-Agent Reasoning Architecture

本指南完整描述了 Salon 系统中图谱驱动会话的运行机制——从选定话题开始讨论，到话题结束归档的全流程。

---

## 目录

1. [架构总览](#1-架构总览)
2. [核心概念](#2-核心概念)
3. [会话生命周期](#3-会话生命周期)
4. [单轮执行流水线](#4-单轮执行流水线)
5. [Agent 发言流程](#5-agent-发言流程)
6. [Claim Graph 状态机](#6-claim-graph-状态机)
7. [终止条件与收尾](#7-终止条件与收尾)
8. [输出与归档](#8-输出与归档)
9. [配置参考](#9-配置参考)

---

## 1. 架构总览

### 1.1 设计哲学

系统遵循三条铁律：

| 铁律 | 含义 |
|------|------|
| **代码优先于提示** (Code over Prompt) | 所有结构性不变量（图完整性、状态转换、行为信号、终止条件）由确定性 Python 代码维护，LLM 只负责填充内容 |
| **引力优于碰撞** (Gravity over Collision) | 不硬拒任何 Claim，而是通过图拓扑和多 Agent 博弈自然淘汰弱主张 |
| **信息不对称创造认知红利** (Information Asymmetry) | 每个 Agent 获得个性化的上下文视图，而非所有人看到相同内容 |

### 1.2 四层架构

```
┌─────────────────────────────────────────────────┐
│  路由层 (Routing Layer)                          │
│  双轨上下文构建 · 认识论终止开关 · 调度器 · 人类干预  │
├─────────────────────────────────────────────────┤
│  计算层 (Compute Layer)                          │
│  异构 Agent 阵列 · 软输出验证器 · Claim 提取器     │
├─────────────────────────────────────────────────┤
│  控制层 (Control Layer)                          │
│  图控制器 · 警告哨兵 · 认识论标记器                 │
├─────────────────────────────────────────────────┤
│  状态层 (State Layer)                            │
│  Claim Graph · 对话日志 · 警告日志 · 白板           │
└─────────────────────────────────────────────────┘
```

### 1.3 核心模块映射

| 架构组件 | 源码文件 | 职责 |
|---------|---------|------|
| Claim Graph (状态引擎) | `src/core/claim_graph.py` | 唯一事实源，管理所有 Claim 节点及其逻辑关系 |
| GraphPolicy (控制层) | `src/core/graph_policy.py` | 纯代码决策引擎，计算焦点问题、发言优先级、生成中性通知 |
| ClaimExtractor (提取器) | `src/core/claim_extractor.py` | 将 Agent 自由文本输出转为结构化 `ClaimOperation` |
| ClaimValidator (验证器) | `src/core/claim_validator.py` | 语义一致性检查，"标记而非拒绝" |
| EpistemicTagger (标记器) | `src/core/epistemic_tagger.py` | 检查认识论层次依赖，标记不充分的主张 |
| SoftGateway (软网关) | `src/core/soft_gateway.py` | JSON 格式安全网，最多重试 2 次后强制接受 |
| SessionController (状态机) | `src/core/session_controller.py` | 聚合多状态机，每轮生成 `RoundDirective` |
| SchedulingState (调度状态) | `src/core/scheduling_state.py` | 全局调度健康指标，第三层硬规则防线 |
| InjectionRouter (注入路由器) | `src/core/injection_router.py` | 将信号数据转为条件文本注入提示 |

---

## 2. 核心概念

### 2.1 Claim（主张）

Claim 是图中的基本节点，代表一次发言中的核心论点。

```python
class Claim:
    # 身份
    id: str                    # 如 "claim_001"
    author: str                # Agent ID
    round_introduced: int      # 引入轮次

    # 内容
    content: str               # 核心论点（≤100字）
    evidence: str              # 支撑证据

    # 认识论属性
    epistemic_layer: EpistemicLayer  # OBSERVATION / EXPLANATION / EXPLOITATION / JUSTIFICATION
    grounding: GroundingTag          # VERIFIED / UNVERIFIED / LACKING_GROUNDING / NEEDS_REVIEW
    depends_on: list[str]            # 依赖的其他 Claim ID

    # 逻辑关系
    type: ClaimType            # THESIS / REBUTTAL / EXTENSION / CONCESSION / IGNORE / QUESTION
    responds_to: str | None    # 回应的目标 Claim ID
    challenged_by: list[str]   # 挑战此 Claim 的 Claim ID 列表

    # 计数器
    support_count: int         # 支持计数
    challenge_count: int       # 挑战计数
    ignore_count: int          # 忽略计数

    # 生命周期
    status: ClaimStatus        # 见下方状态机
    survived_rounds: int       # 存活轮次
    last_response_round: int   # 最后被回应的轮次
```

### 2.2 ClaimStatus（主张状态）

```
UNCHALLENGED ──┬──→ ACTIVE ──┬──→ CONSENSUS (存活≥4轮且未被挑战)
               │             │
               │             ├──→ CHALLENGED ──→ ABANDONED (超时未回应)
               │             │
               │             └──→ CONCEDED (作者承认)
               │
               └──→ IGNORED (被3人忽略后自动修剪)
```

- **UNCHALLENGED**: 新提出的 Thesis，尚未有人回应
- **ACTIVE**: 有人回应（支持或挑战），正在讨论中
- **CHALLENGED**: 被直接反驳
- **CONSENSUS**: 存活足够多轮且未被挑战，达成共识
- **ABANDONED**: 被挑战后超时未回应
- **CONCEDED**: 作者主动承认被驳倒
- **IGNORED**: 被多人忽略后自动修剪

### 2.3 认识论层次 (EpistemicLayer)

```
JUSTIFICATION (终极辩护)    ← 最高层，依赖 EXPLANATION 或 EXPLOITATION
    ↑
EXPLOITATION (推演应用)      ← 依赖 EXPLANATION
    ↑
EXPLANATION (因果解释)       ← 依赖 OBSERVATION
    ↑
OBSERVATION (事实观察)       ← 最底层，无依赖
```

高层 Claim 必须有低层依赖才能获得 `VERIFIED` 标记，否则会被标记为 `UNVERIFIED` 或 `LACKING_GROUNDING`。这是**软约束**——不阻止进入图，但其他 Agent 可以看到标记并发起攻击。

### 2.4 ClaimType（主张类型）

| 类型 | 含义 | 对目标的影响 |
|------|------|------------|
| `THESIS` | 新论点 | 无目标时状态为 UNCHALLENGED |
| `REBUTTAL` | 反驳 | 目标变为 CHALLENGED（无论当前是 UNCHALLENGED 还是 ACTIVE） |
| `EXTENSION` | 扩展/支持 | 目标 support_count +1，UNCHALLENGED → ACTIVE |
| `CONCESSION` | 承认 | 目标保持状态；发言者自己针对同一目标的反驳 → CONCEDED |
| `IGNORE` | 忽略 | 目标 ignore_count +1，≥3 自动修剪 |
| `QUESTION` | 提问 | 作为问题节点存在 |

### 2.5 Question Node（问题节点）

Claim Graph 不仅追踪 Claim，还追踪讨论中的问题。每个问题有覆盖度评分（0-1），基于：
- 关联 Claim 数量
- 作者多样性
- 挑战深度

`GraphPolicy` 会自动选择覆盖度最低的活跃问题作为本轮焦点。

---

## 3. 会话生命周期

### 3.1 启动阶段

```
用户输入话题
    │
    ▼
Orchestrator.__init__()
    ├── 创建 SessionManager（生成 session_id）
    ├── 加载配置 (config/default.yaml + local.yaml)
    ├── 加载参与者 Soul 文件 (config/souls/*.md)
    ├── 初始化 MemorySystem（流 + 白板 + Agent 记忆）
    ├── 初始化 ClaimGraph（空图或从磁盘恢复）
    └── 创建 ModeContext（共享状态袋）
    │
    ▼
SalonModeStrategy.setup(ctx)
    ├── 创建 ModeratorAgent + ScribeAgent
    ├── 初始化 RoundMonitor / SchedulingState
    ├── 创建 TopicStrategist → 生成讨论路线图
    ├── 构建 AgendaGraph（讨论阶段/问题的图）
    ├── 创建 SessionController
    │     ├── DimensionState（维度状态）
    │     ├── PhaseState（阶段状态）
    │     ├── QualityGate（质量门）
    │     └── AgendaGraph（议程图）
    ├── 创建 GraphPolicy（图决策引擎）
    └── 初始化 EpisodeTracker
```

### 3.2 主循环

```
while not should_continue():
    │
    ├── 检查人类输入（非阻塞）
    │     /pause, /resume, /ask, /topic, /summarize,
    │     /whiteboard, /notebook, /end, /inject, /skip, /status
    │
    ├── execute_round(ctx)  ← 核心，见第4节
    │
    ├── 摘要旧消息（每5轮压缩一次）
    │
    └── 保存 token 用量
```

### 3.3 收尾阶段

```
主循环结束
    │
    ├── CLOSING 轮：每位参与者给出总结发言
    │
    └── wrap_up()
          ├── 生成讨论摘要 (Markdown)
          ├── 保存白板到磁盘
          ├── 保存 AgendaGraph
          ├── 保存 ClaimGraph (JSON)
          ├── 保存 EpisodeTracker
          └── 保存对话转录 (JSONL)
```

---

## 4. 单轮执行流水线

每一轮讨论按以下 8 步流水线执行：

```
┌──────────────────────────────────────────────────────────┐
│                    单轮执行流水线                           │
│                                                          │
│  Step 1: Perceive（感知）                                 │
│    SessionController.advance_round()                     │
│    → RoundDirective (维度/阶段/焦点问题)                    │
│                                                          │
│  Step 2: Reason（推理）                                   │
│    GraphPolicy.compute_round_focus()                     │
│    → 焦点问题 + 压力 Claim + 是否继续                      │
│    GraphPolicy.compute_speaker_priority()                │
│    → 发言优先级排序                                        │
│                                                          │
│  Step 3: Signal（信号计算）                                │
│    计算 RoundSignals (密度/可读性/锚点/新颖度)               │
│    计算 RawSignals → SchedulingState                      │
│                                                          │
│  Step 4: Inject（注入）                                   │
│    InjectionRouter → 条件文本注入提示                       │
│    ClaimInjectionRouter → 中性事实通知                     │
│                                                          │
│  Step 5: Act（行动）                                      │
│    按优先级依次让 Agent 发言                                │
│    每次发言：两阶段 LLM 调用（见第5节）                      │
│                                                          │
│  Step 6: Extract & Verify（提取与验证）                    │
│    SoftGateway → ClaimExtractor → ClaimValidator          │
│    → EpistemicTagger → ClaimGraph.add_claim()            │
│                                                          │
│  Step 7: Emit Signals（发射信号）                          │
│    Scribe 更新白板 + 结构化分析                             │
│    SessionController 消费健康信号                           │
│    SchedulingState 后处理硬规则                             │
│                                                          │
│  Step 8: Terminate（终止检查）                             │
│    ClaimGraph.advance_all_survival()                     │
│    ClaimGraph.check_abandoned()                          │
│    should_continue() 检查                                 │
└──────────────────────────────────────────────────────────┘
```

### 4.1 Step 1: Perceive（感知）

`SessionController.advance_round()` 聚合多个状态机，生成 `RoundDirective`：

```python
@dataclass
class RoundDirective:
    dimension_id: str          # 当前讨论维度
    dimension_label: str       # 维度标签
    phase: Phase               # EXPLORATION / DEEPENING / CONVERGENCE / CLOSING
    should_switch_dim: bool    # 是否应切换维度
    switch_reason: str         # 切换原因
    current_question: str      # 当前焦点问题（来自 AgendaGraph）
    uncovered_dims: list       # 尚未讨论的维度
    should_elevate: bool       # 是否应提升抽象层次
    arc_phase: str             # 叙事弧阶段
```

维度切换触发条件：
- 每节点轮次超时 (`max_rounds_per_node`)
- 连续低锚点覆盖
- 话题耗尽（无新观点）
- Scribe 健康信号（偏离主题、重复）
- ClaimGraph "终止开关"（所有 Claim 被挑战、无新 Claim、覆盖充分）

### 4.2 Step 2: Reason（推理）

`GraphPolicy` 是纯代码决策引擎，零 LLM 调用：

**焦点计算** (`compute_round_focus`)：
1. 检查 `ClaimGraph.should_continue()` — 新颖度是否低于阈值
2. 选择覆盖度最低的活跃问题 (`get_focus_question()`)
3. 收集需要回应的压力 Claim (`get_unresponded_pressure()`)
4. 生成中性通知文本（如 "Agent X 有 2 个未回应的挑战"）

**发言优先级** (`compute_speaker_priority`)：

| 因素 | 权重 | 说明 |
|------|------|------|
| 沉默轮次 | 35 | 沉默越久分越高，≥3轮触发红线保护（999分） |
| Claim 回应压力 | 30 | 未回应的挑战越多分越高 |
| 直接提问 | 25 | 被直接提问的 Agent 分高 |
| 提及次数 | 10 | 被其他 Agent 提及 |
| 连续发言惩罚 | -10 | 连续发言扣分 |
| 问题所有权 | 15 | 提出焦点问题的 Agent 分高 |

### 4.3 Step 3-4: Signal & Inject（信号与注入）

**信号计算**：从最近消息中提取密度、可读性、新颖度、锚点等指标。

**注入路由器** (`InjectionRouter`) 将信号转为条件文本：

| 信号 | 触发条件 | 注入文本示例 |
|------|---------|------------|
| 密度过高 | 抽象概念密度超阈值 | "请用具体例子说明" |
| 可读性低 | 句子过长/过复杂 | "请简化表达" |
| 停滞 | 连续多轮无新观点 | "考虑换个角度" |
| 锚点偏离 | 讨论偏离核心问题 | "请回到核心问题" |

**Claim 注入路由器** (`ClaimInjectionRouter`) 从 ClaimGraph 生成中性事实：

| 事实类型 | 示例 |
|---------|------|
| 未回应挑战 | "你有 2 个未回应的反驳 (claim_003, claim_007)" |
| 未验证主张 | "claim_005 标记为 [Unverified]" |
| 共识形成 | "claim_001 已达成共识" |
| 新颖度下降 | "最近 3 轮新 Claim 数量下降" |

### 4.4 Step 5-6: Act & Extract（行动与提取）

Agent 发言后，输出经过以下管道：

```
Agent 自由文本输出
    │
    ▼
SoftGateway.validate_and_retry()
    ├── JSON 解析成功 → 继续
    ├── 解析失败 → 重试（最多2次）
    └── 全部失败 → 强制接受，标记 warning
    │
    ▼
ClaimExtractor.extract_claim_operation()
    ├── 映射 speech_type → ClaimType
    ├── 提取核心论点（去礼貌前缀，≤100字）
    ├── 解析 responds_to 目标
    └── 提取 new_claims (NewClaimDetail)
    │
    ▼
ClaimValidator.validate()
    ├── 检查 responds_to 目标是否存在
    ├── 可选：余弦相似度检查（反自指悖论）
    ├── 检查操作一致性（REBUTTAL 需含否定信号）
    └── 标记 NEEDS_REVIEW（不阻止）
    │
    ▼
EpistemicTagger.tag()
    ├── OBSERVATION → VERIFIED（自动通过）
    ├── EXPLANATION → 检查是否有 OBSERVATION 依赖
    ├── EXPLOITATION → 检查是否有 EXPLANATION 依赖
    └── JUSTIFICATION → 检查是否有 EXPLANATION/EXPLOITATION 依赖
    │
    ▼
ClaimGraph.add_claim()
    ├── 分配 ID (claim_001, claim_002, ...)
    ├── 触发目标状态转换
    │     REBUTTAL → 目标变为 CHALLENGED
    │     EXTENSION → 目标 support_count +1
    │     IGNORE → 目标 ignore_count +1
    └── 插入图中
```

### 4.5 Step 7-8: Signal Emission & Termination（信号发射与终止）

**Scribe 同步**：每轮所有 Agent 发言后，Scribe 更新白板并执行结构化分析，产生健康信号：
- 重复检测 → 加速耗尽检测
- 抽象漂移 → 触发提升
- 偏离主题 → 强制维度切换

**图状态推进**：
```python
# 每轮结束时调用
claim_graph.advance_all_survival()  # 存活≥4轮的 UNCHALLENGED → CONSENSUS
claim_graph.check_abandoned()       # 超时未回应的 CHALLENGED → ABANDONED
```

---

## 5. Agent 发言流程

每个 Agent 的发言是**两阶段 LLM 调用**：

### 5.1 Phase 1: Route Decision（路线决策）

```
输入：
  - 完整上下文（对话历史 + 白板 + 记忆）
  - ClaimGraph 拓扑摘要
  - 焦点问题
  - 个性化压力文本
  - 策略目录（可用的 speech_type 列表）
  - 姿态库（可用的 posture 列表）

LLM 输出（纯文本）：
  - speech_type: Thesis / Dissent / Extend / Concede / ...
  - posture: 切入讨论的角度
  - scenario: 对当前讨论地形的评估
  - rhetorical_intent: 修辞意图
  - target_claim_id: 要回应的 Claim ID（如有）
```

### 5.2 Phase 2: Speech Generation（发言生成）

```
输入：
  - Phase 1 的 RouteDecision（作为约束）
  - Soul 策略模块（根据 speech_type 加载）
  - 姿态指令
  - 当前问题
  - GLUE 指令（最终防线：确保输出包含结构化字段）

LLM 输出（JSON）→ SpeechOutput:
  - review: 对讨论的简要回顾
  - thought: 内部思考过程（不展示给其他 Agent）
  - speech: 实际发言内容
  - speech_type: 操作类型
  - mentions: 提到的其他 Agent
  - stance_update: 立场更新
  - operation: 图操作声明
  - new_claims: 新主张列表 (NewClaimDetail)
```

### 5.3 对话位置计算

Agent 在对话中的位置由纯代码计算：

| 位置 | 条件 | 影响 |
|------|------|------|
| `FIRST` | 本轮第一个发言 | 无压力约束 |
| `NAMED` | 被其他 Agent 点名 | 必须回应点名内容 |
| `FOLLOW` | 紧接在某 Agent 之后发言 | 可以延续话题 |
| `REJOIN` | 沉默多轮后重新发言 | 需要重新定位 |

### 5.4 Soul 分层提示架构

```
Layer 0: Core Text（核心身份，始终加载）
    │
    ▼
Layer 1: Strategy Module（根据 speech_type 选择）
    ├── 认知工具（根据 rhetorical_intent + dialogue_position）
    ├── 语气（根据 energy + position）
    ├── 目标
    └── 禁忌
    │
    ▼
Layer 2: Scene Modifiers（根据 scene_context 动态加载）
    ├── abstract → 抽象场景修饰
    ├── evidence → 证据场景修饰
    ├── emotional → 情感场景修饰
    └── home_ground → 主场场景修饰
```

---

## 6. Claim Graph 状态机

### 6.1 完整状态转换图

```
                    ┌──────────────────────────────────────┐
                    │                                      │
                    ▼                                      │
              ┌──────────┐    被反驳     ┌───────────┐     │
  新 THESIS → │UNCHALLENGED│──────────→│ CHALLENGED │     │
              └─────┬────┘            └─────┬──────┘     │
                    │ 存活≥4轮               │             │
                    │ 且无挑战               │ 超时未回应    │
                    ▼                       ▼             │
              ┌──────────┐           ┌───────────┐       │
              │CONSENSUS │           │ ABANDONED  │       │
              └──────────┘           └───────────┘       │
                    │                                      │
                    │         被扩展        ┌──────────┐   │
                    ├────────────────────→│  ACTIVE   │───┘
                    │                      └─────┬────┘
                    │                            │
                    │         作者承认             │
                    │                            ▼
                    │                      ┌───────────┐
                    │                      │ CONCEDED  │
                    │                      └───────────┘
                    │
                    │         被3人忽略
                    │                      ┌───────────┐
                    └────────────────────→│  IGNORED  │
                                          └───────────┘
```

### 6.2 状态转换规则

| 转换 | 触发条件 | 执行方 |
|------|---------|-------|
| → UNCHALLENGED | 新 THESIS 无目标 | `add_claim()` |
| → ACTIVE | 收到 EXTENSION（非反驳的回应） | `add_claim()` |
| → CHALLENGED | 被 REBUTTAL（无论之前是 UNCHALLENGED 还是 ACTIVE） | `mark_challenged()` |
| → CONSENSUS | 存活 ≥4 轮且未被挑战 | `advance_all_survival()` |
| → ABANDONED | 被挑战后超时未回应（且作者未间接捍卫） | `check_abandoned()` |
| → CONCEDED | 作者通过 CONCESSION 操作主动让步 | `add_claim()` |
| → IGNORED | ignore_count ≥ 3 | `mark_ignored()` |

**间接捍卫机制**：当 Agent A 的 Claim 1 被 Agent B 的 Claim 2 挑战时，如果 Agent A 创建 Claim 3 反驳 Claim 2（孙子节点），系统识别为对 Claim 1 的间接捍卫，不会将其标记为 ABANDONED，也不会对其施加未回应压力。

### 6.3 新颖度计算

```python
novelty_score = claim_graph.compute_novelty(recent_rounds=3)
# 基于最近3轮新 Claim 的速度
# 0.0 = 无新内容，1.0 = 大量新内容

should_continue = claim_graph.should_continue(
    min_claims=3,           # 至少3个Claim
    novelty_threshold=0.2   # 新颖度低于0.2触发终止
)
```

---

## 7. 终止条件与收尾

### 7.1 自然终止条件

满足以下**任一**条件时，讨论自然结束：

1. **达到最大轮次** (`max_rounds`，默认50)
2. **新颖度枯竭** — 连续多轮 `novelty_score < 0.2`
3. **ClaimGraph 终止开关** — 所有 Claim 被挑战且无新 Claim，或覆盖充分
4. **PhaseState 进入 CLOSING** — 基于覆盖度和耗尽度的状态机转换
5. **人类手动终止** — 输入 `/end` 命令

### 7.2 终止保护

- **最小轮次保护** — 前 `min_rounds`（默认10）轮不会触发自然终止
- **沉默保护** — 没有 Agent 会被完全排除在发言之外
- **红线保护** — 沉默 ≥3 轮的 Agent 强制获得最高发言优先级（999分）

### 7.3 收尾流程

```
should_continue() 返回 False
    │
    ▼
Orchestrator 进入 CLOSING 阶段
    │
    ├── 每位参与者给出总结发言（不进行图操作）
    │
    └── wrap_up()
          │
          ├── 生成讨论摘要 (Markdown)
          │     ├── 话题概述
          │     ├── 关键论点
          │     ├── 共识与分歧
          │     └── 未解决问题
          │
          ├── 保存所有状态到磁盘
          │     ├── 白板 (whiteboard.md)
          │     ├── AgendaGraph (agenda.json)
          │     ├── ClaimGraph (claim_graph.json)
          │     ├── EpisodeTracker (episodes.json)
          │     ├── Agent 记忆 (agent_memories/*.json)
          │     └── 对话转录 (transcript.jsonl)
          │
          └── 输出统计
                ├── 总轮次
                ├── 每位 Agent 发言次数
                ├── Claim 统计（总数/共识/放弃/忽略）
                └── Token 用量
```

---

## 8. 输出与归档

### 8.1 输出文件清单

| 文件 | 格式 | 内容 |
|------|------|------|
| `transcript.jsonl` | JSONL | 完整对话转录，每行一条消息 |
| `whiteboard.md` | Markdown | 最终白板状态（共识/分歧/待探索） |
| `claim_graph.json` | JSON | Claim Graph 完整快照 |
| `agenda.json` | JSON | AgendaGraph 最终状态 |
| `episodes.json` | JSON | 问题 Episode 追踪记录 |
| `digest.md` | Markdown | 讨论摘要（自动生成） |
| `agent_memories/*.json` | JSON | 每位 Agent 的 ArgumentStack |
| `token_usage.json` | JSON | Token 消耗统计 |

### 8.2 Claim Graph 归档格式

```json
{
  "claims": {
    "claim_001": {
      "id": "claim_001",
      "author": "philosopher_east",
      "round_introduced": 1,
      "content": "自由意志是一种幻觉",
      "evidence": "神经科学实验显示决策先于意识",
      "type": "THESIS",
      "status": "CONSENSUS",
      "epistemic_layer": "EXPLANATION",
      "grounding": "VERIFIED",
      "depends_on": ["claim_000"],
      "responds_to": null,
      "challenged_by": ["claim_003"],
      "support_count": 2,
      "challenge_count": 1,
      "survived_rounds": 6
    }
  },
  "questions": {
    "q_001": {
      "id": "q_001",
      "content": "自由意志是否存在？",
      "status": "WELL_COVERED"
    }
  }
}
```

### 8.3 Episode 归档格式

```json
{
  "episodes": [
    {
      "id": "ep_001",
      "question": "自由意志是否存在？",
      "intent": "探索自由意志的本体论地位",
      "speech_ids": ["msg_001", "msg_002", "msg_003"],
      "start_round": 1,
      "end_round": 4,
      "outcome": {
        "positions_emerged": ["决定论 vs 相容论"],
        "unresolved_tensions": ["量子随机性是否等同于自由"],
        "coverage_quality": 0.85
      }
    }
  ]
}
```

---

## 9. 配置参考

### 9.1 Claim Graph 配置

```yaml
claim_graph:
  consensus_survival_rounds: 4    # Claim 存活多少轮后晋升为共识
  abandon_threshold: 3            # 被挑战后多少轮未回应标记为放弃
  ignore_prune_threshold: 3       # 被多少人忽略后自动修剪
```

### 9.2 调度配置

```yaml
intent_engine:
  silence_weight: 35              # 沉默权重
  question_weight: 25             # 直接提问权重
  mention_weight: 15              # 提及权重
  strategist_weight: 20           # 战略家偏好权重
  consecutive_penalty: -10        # 连续发言惩罚
  red_line_threshold: 3           # 沉默红线阈值
```

### 9.3 议程配置

```yaml
agenda:
  max_rounds_per_node: 4          # 每个议程节点最大轮次
  adaptive_exploration: true      # 自适应探索
  dynamic_nodes_allowed: true     # 允许动态添加节点
  max_dynamic_nodes: 5            # 最大动态节点数
```

### 9.4 角色约束配置（GMARA）

```yaml
role_constraints:
  builder:                        # 建构者角色
    allowed_operations: [THESIS, EXTENSION]
    forbidden_operations: [REBUTTAL]
  skeptic:                        # 怀疑者角色
    allowed_operations: [REBUTTAL, QUESTION, IGNORE]
    forbidden_operations: []
  observer:                       # 观察者角色
    allowed_operations: [EXTENSION, CONCESSION]
    forbidden_operations: [REBUTTAL]
```

### 9.5 上下文预算配置

```yaml
context_allocation:
  system_prompt: 500              # 系统提示 token 预算
  soul: 800                       # Soul 人格 token 预算
  whiteboard: 1500                # 白板 token 预算
  recent_messages: 2000           # 最近消息 token 预算
  topology: 800                   # 图拓扑 token 预算
  pressure_text: 400              # 压力文本 token 预算
  memory: 600                     # Agent 记忆 token 预算
  total: 12000                    # 总上下文窗口
```

---

## 附录：完整数据流图

```
用户话题
    │
    ▼
┌─────────────┐    路线图     ┌──────────────┐
│ TopicStrategist │──────────→│ AgendaGraph  │
└─────────────┘              └──────┬───────┘
                                    │
                                    ▼
┌─────────────┐  RoundDirective  ┌──────────────┐
│ SessionController│◄────────────│  各状态机聚合  │
└──────┬──────┘                  └──────────────┘
       │
       ▼
┌─────────────┐  焦点+优先级   ┌──────────────┐
│  GraphPolicy │─────────────→│ 上下文组装    │
└──────┬──────┘              └──────┬───────┘
       │                            │
       │ 读取                        │ 注入
       ▼                            ▼
┌─────────────┐              ┌──────────────┐
│ ClaimGraph  │◄─────────────│   Agent LLM  │
│ (状态引擎)   │              │  (两阶段调用)  │
└──────┬──────┘              └──────┬───────┘
       │                            │
       │ 状态推进                     │ 自由文本
       ▼                            ▼
┌─────────────┐              ┌──────────────┐
│ advance_all │              │ SoftGateway  │
│ _survival() │              │ (格式安全网)   │
└─────────────┘              └──────┬───────┘
                                    │
                                    ▼
                             ┌──────────────┐
                             │ClaimExtractor│
                             │ (结构化提取)   │
                             └──────┬───────┘
                                    │
                                    ▼
                             ┌──────────────┐
                             │ClaimValidator│
                             │ (语义验证)     │
                             └──────┬───────┘
                                    │
                                    ▼
                             ┌──────────────┐
                             │EpistemicTagger│
                             │ (认识论标记)   │
                             └──────┬───────┘
                                    │
                                    ▼
                             ┌──────────────┐
                             │ClaimGraph    │
                             │ .add_claim() │
                             └──────────────┘
```

---

> **关键洞察**：系统采用**双决策路径**——基于图的代码路径（GraphPolicy + ClaimGraph + SessionController 状态机）确定性地处理结构性决策（谁发言、聚焦什么），而 LLM 调用只负责内容生成（说什么）。信号注入系统将代码计算的指标转为自然语言提示，桥接两条路径。
