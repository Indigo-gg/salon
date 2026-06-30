# Talk-Graph + Multi-Mode 合并方案

> 将 talk-graph 的图规划逻辑整合到 multi-mode 的可扩展架构中

版本：v1.0
日期：2026-06-27
状态：方案设计

---

## 一、合并目标

### 1.1 核心需求

将 talk-graph 分支的**图规划逻辑**（AgendaGraph、ClaimGraph、GraphPolicy）整合到 multi-mode 分支的**可扩展架构**（EDAS）中，实现：

1. **逻辑复用**：保留 talk-graph 的图规划能力（议程管理、论点追踪、焦点调度）
2. **架构统一**：在 EDAS 的事件驱动框架下运行，保持可扩展性
3. **模式解耦**：图规划逻辑作为 Salon 模式的特化实现，不污染通用架构

### 1.2 两个分支的核心组件对照

| talk-graph 组件 | 功能 | EDAS 对应组件 | 整合方式 |
|----------------|------|--------------|---------|
| `AgendaGraph` | 议程图管理（阶段、节点、探索策略） | `Projection` | → `AgendaGraphProjection` |
| `ClaimGraph` | 论点图谱（论点状态、关系、覆盖度） | `Projection` | → `ClaimGraphProjection` |
| `GraphPolicy` | 图谱驱动决策（焦点、优先级、通知） | `Scheduler` + `ContextProvider` | 拆分为 `GraphScheduler` + `TopologyProvider` |
| `InjectionRouter` | 压力注入 | `ContextProvider` | → `PressureProvider` |

---

## 二、架构设计

### 2.1 整体架构图

```
┌─────────────────────────────────────────────────────────────────┐
│                         Agent Runtime                            │
│                                                                  │
│  ① ContextAssembler 组装个性化上下文                               │
│     ├── SoulProvider（人格）                                      │
│     ├── TopologyProvider（论点拓扑）  ← 来自 ClaimGraphProjection │
│     ├── AgendaProvider（议程状态）    ← 来自 AgendaGraphProjection│
│     ├── PressureProvider（压力注入）  ← 来自 GraphPolicy          │
│     └── MemoryProvider（记忆摘要）                                │
│                                                                  │
│  ② ActionSpace.get_available() 获取合法动作列表                   │
│     └── Salon 动作：propose_thesis / rebuttal / extend / ...     │
│                                                                  │
│  ③ LLM 选择动作 + 填充参数                                       │
│                                                                  │
│  ④ 生成 Event → append 到 EventStream                           │
│                                                                  │
│  ⑤ Projection 更新                                              │
│     ├── ClaimGraphProjection（论点图谱更新）                      │
│     ├── AgendaGraphProjection（议程状态更新）                     │
│     └── MemoryProjection（记忆压缩）                              │
│                                                                  │
│  ⑥ GraphScheduler 计算下一位发言者                                │
│     └── 综合：沉默轮次 + 未回应挑战 + 议程焦点 + 问题提出者        │
│                                                                  │
└─────────────────────────────────────────────────────────────────┘
```

### 2.2 数据流：一次 Agent 发言的完整旅程

```
Step 1 — 上下文组装
  ContextAssembler 从各 Provider 收集信息：
    SoulProvider        → "你是哲学家，擅长分析..."
    TopologyProvider    → "当前论点拓扑：Claim 1 被 Claim 2 挑战..."
    AgendaProvider      → "当前焦点问题：自由意志是否存在？（覆盖度 30%）"
    PressureProvider    → "你有 1 项论点被挑战后未回应"
    MemoryProvider      → "3 轮前你提出决定论反驳..."

Step 2 — 合法动作过滤
  ActionSpace.get_available(agent_id="A", state=current_state) 返回：
    ✅ propose_thesis   — 随时可用
    ✅ rebuttal         — 有可反驳的论点
    ✅ extend           — 有可扩展的论点
    ✅ concede          — 有可承认的论点
    ✅ ignore           — 随时可用
    ✅ idle             — 兜底

Step 3 — LLM 选择动作
  通过 Function Calling，LLM 选择：
    → rebuttal(target="claim_002", content="决定论无法解释量子不确定性")

Step 4 — 生成事件
  SpeechEvent:
    type = "rebuttal"
    agent_id = "A"
    payload = {target: "claim_002", content: "决定论无法解释量子不确定性"}
    visible_to = ["*"]  // 公开言论

Step 5 — 投影更新
  ClaimGraphProjection.on_event(event):
    → 新增 Claim（type=REBUTTAL, responds_to=claim_002）
    → 更新 claim_002 状态为 CHALLENGED
  AgendaGraphProjection.on_event(event):
    → 更新当前节点的讨论轮数
    → 检查覆盖度变化

Step 6 — 调度
  GraphScheduler.compute_priority():
    → 综合评分：沉默轮次 × 0.3 + 未回应挑战 × 0.4 + 议程焦点 × 0.2 + 随机 × 0.1
    → 返回排序列表
```

---

## 三、组件详细设计

### 3.1 AgendaGraphProjection（新增）

**职责**：将 talk-graph 的 `AgendaGraph` 封装为 EDAS Projection。

```python
class AgendaGraphState(ModeState):
    """议程图状态，供 Provider 和 Rule 读取。"""
    topic: str
    core_question: str
    current_node_id: str | None
    exploration_strategy: str  # breadth / depth / adaptive
    stages: list[dict]         # 阶段列表
    nodes: list[dict]          # 节点列表（含状态、覆盖度）
    coverage_summary: dict     # 各节点覆盖度汇总

class AgendaGraphProjection(Projection):
    projection_id = "agenda_graph"

    def __init__(self):
        super().__init__()
        self._graph = AgendaGraph(topic="", core_question="")

    def _process_event(self, event: Event):
        """根据事件更新议程图状态。"""
        if event.type == "speech":
            self._handle_speech_event(event)
        elif event.type == "round_end":
            self._handle_round_end(event)
        elif event.type == "agenda_advance":
            self._handle_advance(event)

    def _handle_speech_event(self, event: Event):
        """发言事件：更新当前节点的讨论轮数和覆盖度。"""
        current_node = self._graph.get_current_node()
        if current_node:
            self._graph.increment_rounds(current_node.id)
            # 根据发言内容判断覆盖质量（可选，需 LLM 辅助）

    def _handle_advance(self, event: Event):
        """议程推进事件：切换到下一个节点。"""
        next_node_id = event.payload.get("next_node_id")
        if next_node_id:
            self._graph.advance_node(next_node_id)

    def get_state(self) -> AgendaGraphState:
        return AgendaGraphState(
            topic=self._graph.topic,
            core_question=self._graph.core_question,
            current_node_id=self._graph.current_node_id,
            exploration_strategy=self._graph.exploration_strategy.value,
            stages=[...],
            nodes=[...],
            coverage_summary=self._compute_coverage_summary(),
        )
```

**关键测试**：
```python
def test_agenda_advance():
    """议程推进后，当前节点切换。"""
    proj = AgendaGraphProjection()
    proj.on_event(agenda_advance_event(next_node_id="node_2"))
    assert proj.get_state().current_node_id == "node_2"

def test_rounds_increment():
    """发言后，当前节点轮数增加。"""
    proj = AgendaGraphProjection()
    proj.on_event(speech_event("A", "content"))
    state = proj.get_state()
    assert state.nodes[0].rounds_discussed == 1
```

### 3.2 ClaimGraphProjection（已有，增强）

**职责**：将 talk-graph 的 `ClaimGraph` 封装为 EDAS Projection。

```python
class ClaimGraphState(ModeState):
    """论点图谱状态。"""
    nodes: list[dict]          # 所有 Claim 节点
    edges: list[dict]          # Claim 之间的关系
    focus_question: str | None # 当前焦点问题
    novelty_score: float       # 新颖度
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
```

### 3.3 GraphScheduler（新增）

**职责**：将 talk-graph 的 `GraphPolicy` 调度逻辑整合到 EDAS Scheduler。

```python
class GraphScheduler(Scheduler):
    """图谱驱动调度器，综合议程图和论点图谱的调度策略。"""

    # 权重配置（来自 GraphPolicy）
    CLAIM_RESPONSE_WEIGHT = 30.0   # 有未回应挑战的加分
    QUESTION_OWNER_WEIGHT = 15.0   # 当前问题的提出者加分
    SILENCE_WEIGHT = 35.0          # 沉默轮数权重
    SILENCE_SATURATE = 4           # 沉默轮数饱和点
    AGENDA_FOCUS_WEIGHT = 20.0     # 议程焦点权重（新增）
    DIRECT_QUESTION_BONUS = 25.0   # 被直接提问的加分
    MENTION_WEIGHT = 10.0          # 被提及的权重
    CONSECUTIVE_PENALTY = -10.0    # 连续发言的惩罚

    def compute_priority(
        self, agents: list[str], state: ModeState, projections: dict
    ) -> PriorityResult:
        """计算发言优先级。"""
        scores: dict[str, float] = {}
        details: dict[str, SpeakerScore] = {}

        claim_graph_state = projections.get("claim_graph")
        agenda_graph_state = projections.get("agenda_graph")

        for agent_id in agents:
            score = SpeakerScore(agent_id=agent_id)

            # 1. 基础分：沉默轮数
            silence_score = self._compute_silence_score(agent_id, state)
            score.base_score += silence_score

            # 2. 未回应挑战加分
            if claim_graph_state:
                pressure = claim_graph_state.unresponded_pressure.get(agent_id, [])
                if pressure:
                    score.claim_response_score = self.CLAIM_RESPONSE_WEIGHT
                    score.claim_response_score += min(len(pressure) - 1, 2) * 5.0

            # 3. 问题提出者加分
            if claim_graph_state and claim_graph_state.focus_question:
                focus_q = self._get_question_by_id(claim_graph_state, claim_graph_state.focus_question)
                if focus_q and focus_q.get("author") == agent_id:
                    score.question_owner_score = self.QUESTION_OWNER_WEIGHT

            # 4. 议程焦点加分（新增）
            if agenda_graph_state:
                current_node = self._get_current_node(agenda_graph_state)
                if current_node and self._is_node_owner(current_node, agent_id):
                    score.agenda_focus_score = self.AGENDA_FOCUS_WEIGHT

            # 5. 其他因素
            score.base_score += self._compute_mention_score(agent_id, state)
            score.base_score += self._compute_consecutive_penalty(agent_id, state)

            score.total = (
                score.base_score +
                score.claim_response_score +
                score.question_owner_score +
                score.agenda_focus_score
            )
            scores[agent_id] = score.total
            details[agent_id] = score

        # 排序
        ranked = sorted(scores.keys(), key=lambda aid: scores[aid], reverse=True)

        return PriorityResult(
            ranked_ids=ranked,
            scores=scores,
            skip_ids=[],
        )

    def should_continue(self, round: int, projections: dict) -> bool:
        """判断讨论是否应继续。"""
        # 1. 检查终止条件（来自 TerminationPolicy）
        if not self.termination.should_continue(round, projections):
            return False

        # 2. 检查论点图谱终止条件
        claim_graph_state = projections.get("claim_graph")
        if claim_graph_state:
            # 所有问题都 well_covered
            if self._all_questions_well_covered(claim_graph_state):
                return False
            # 新颖度过低
            if claim_graph_state.novelty_score < self.termination.novelty_threshold:
                return False

        # 3. 检查议程图终止条件
        agenda_graph_state = projections.get("agenda_graph")
        if agenda_graph_state:
            # 所有节点都已覆盖
            if self._all_nodes_covered(agenda_graph_state):
                return False

        return True
```

### 3.4 ContextProvider 整合

#### TopologyProvider（增强）

```python
class TopologyProvider(ContextProvider):
    """论点拓扑提供器，从 ClaimGraphProjection 读取状态。"""
    priority = 20

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        claim_graph = state.claim_graph  # 类型化访问
        if not claim_graph:
            return None

        # 三级降级策略
        full = self._format_full(claim_graph, agent_id)
        if estimate_tokens(full) <= max_tokens:
            return full

        local = self._format_local(claim_graph, agent_id, depth=1)
        if estimate_tokens(local) <= max_tokens:
            return local

        ids = self._format_ids_only(claim_graph)
        return ids if estimate_tokens(ids) <= max_tokens else None

    def _format_full(self, state: ClaimGraphState, agent_id: str) -> str:
        """完整拓扑摘要，包含压力提示。"""
        lines = []
        lines.append("【论点拓扑】")

        # 按问题节点组织
        for node in state.nodes:
            if node.get("type") == "QUESTION":
                coverage = node.get("coverage", 0)
                lines.append(f"  问题 {node['id']}: {node['content']}（覆盖度 {coverage:.0%}）")

        # 活跃论点
        lines.append("\n【活跃论点】")
        for node in state.nodes:
            if node.get("type") != "QUESTION" and node.get("status") in ("ACTIVE", "UNCHALLENGED", "CHALLENGED"):
                tags = [node["status"], node.get("epistemic_layer", "")]
                tag_str = ", ".join(filter(None, tags))

                # 压力提示
                pressure_marker = ""
                if node.get("author") == agent_id and node.get("status") == "CHALLENGED":
                    pressure_marker = " [!] 你必须回应"

                lines.append(f"  Claim {node['id']} ({tag_str}): {node['content']}{pressure_marker}")

        return "\n".join(lines)
```

#### AgendaProvider（新增）

```python
class AgendaProvider(ContextProvider):
    """议程状态提供器，从 AgendaGraphProjection 读取状态。"""
    priority = 25

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        agenda = state.agenda_graph
        if not agenda:
            return None

        lines = []
        lines.append("【议程状态】")
        lines.append(f"核心问题：{agenda.core_question}")

        # 当前焦点
        if agenda.current_node_id:
            current_node = self._find_node(agenda, agenda.current_node_id)
            if current_node:
                lines.append(f"当前焦点：{current_node['question']}")
                lines.append(f"  覆盖度：{current_node.get('coverage_quality', 'unknown')}")
                lines.append(f"  已讨论：{current_node.get('rounds_discussed', 0)} 轮")

        # 阶段概览
        lines.append("\n【讨论阶段】")
        for stage in agenda.stages:
            stage_status = self._compute_stage_status(agenda, stage)
            lines.append(f"  {stage['label']}: {stage_status}")

        result = "\n".join(lines)
        return result if estimate_tokens(result) <= max_tokens else None
```

#### PressureProvider（增强）

```python
class PressureProvider(ContextProvider):
    """压力注入提供器，整合 GraphPolicy 的压力逻辑。"""
    priority = 30

    def inject(self, agent_id: str, state: ModeState, max_tokens: int) -> str | None:
        claim_graph = state.claim_graph
        if not claim_graph:
            return None

        pressure = claim_graph.unresponded_pressure.get(agent_id, [])
        if not pressure:
            return None

        lines = []
        lines.append("【待处理事项】")

        for claim_id in pressure[:3]:  # 最多显示 3 条
            claim = self._find_claim(claim_graph, claim_id)
            if claim:
                lines.append(f"  - Claim \"{claim['content'][:30]}\" 被挑战后未回应")

        result = "\n".join(lines)
        return result if estimate_tokens(result) <= max_tokens else None
```

---

## 四、配置文件设计

### 4.1 Salon 模式配置（整合图规划）

```yaml
# config/modes/salon.yaml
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
  claim_graph: ClaimGraphProjection
  agenda_graph: AgendaGraphProjection  # 新增：议程图
  memory: MemoryProjection

# 调度策略
scheduler: graph_scheduler  # 使用图谱驱动调度

# 上下文提供器（按 priority 排序注入）
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topology, priority: 20}       # 论点拓扑
  - {provider: agenda, priority: 25}         # 议程状态（新增）
  - {provider: pressure, priority: 30}       # 压力注入
  - {provider: memory, priority: 40}

# 终止条件
termination:
  min_rounds: 10
  max_rounds: 50
  novelty_threshold: 0.2
  coverage_threshold: 0.8  # 新增：覆盖度阈值

# 议程图配置（新增）
agenda:
  exploration_strategy: adaptive  # breadth / depth / adaptive
  max_dynamic_nodes: 5
```

### 4.2 其他模式配置（保持简洁）

```yaml
# config/modes/interview.yaml
mode: interview

actions: [ask, answer, redirect, summarize, idle]
rules: [strict_alternating_rule]
projections:
  topic_coverage: TopicCoverageProjection
  memory: MemoryProjection
scheduler: round_robin_scheduler
context_providers:
  - {provider: system_rule, priority: 0}
  - {provider: soul, priority: 10}
  - {provider: topic_map, priority: 20}
  - {provider: memory, priority: 30}
termination:
  coverage_threshold: 0.8
```

---

## 五、文件结构

### 5.1 新增文件

```
src/edas/
├── projections/
│   ├── agenda_graph.py      # 新增：AgendaGraphProjection
│   └── claim_graph.py       # 增强：整合 ClaimGraph 逻辑
├── context/
│   ├── agenda_provider.py   # 新增：AgendaProvider
│   └── salon_providers.py   # 增强：TopologyProvider、PressureProvider
└── scheduler.py             # 增强：GraphScheduler

config/modes/
├── salon.yaml               # 增强：添加议程图配置
└── ...                      # 其他模式保持不变

tests/edas/
├── test_agenda_graph_projection.py  # 新增
├── test_graph_scheduler.py          # 新增
└── test_salon_providers.py          # 增强
```

### 5.2 从 talk-graph 迁移的文件

| talk-graph 文件 | 迁移方式 | 目标位置 |
|----------------|---------|---------|
| `src/core/agenda_graph.py` | 封装为 Projection | `src/edas/projections/agenda_graph.py` |
| `src/core/claim_graph.py` | 封装为 Projection | `src/edas/projections/claim_graph.py` |
| `src/core/graph_policy.py` | 拆分为 Scheduler + Provider | `src/edas/scheduler.py` + `src/edas/context/` |

---

## 六、迁移步骤

### 6.1 Phase 0：准备（1 天）

1. **创建 feature 分支**：`feature/merge-talk-graph`
2. **备份现有代码**：确保 multi-mode 分支的 EDAS 实现完整
3. **梳理依赖关系**：确认 talk-graph 的 `AgendaGraph` 和 `ClaimGraph` 无外部依赖

### 6.2 Phase 1：封装 Projection（2 天）

1. **创建 AgendaGraphProjection**：
   - 从 `src/core/agenda_graph.py` 提取核心逻辑
   - 实现 `Projection` 接口（`on_event`、`get_state`、`reset`）
   - 编写单元测试

2. **增强 ClaimGraphProjection**：
   - 确保与 talk-graph 的 `ClaimGraph` 行为一致
   - 添加覆盖度计算、问题节点管理
   - 编写回归测试

### 6.3 Phase 2：整合 Scheduler 和 Provider（2 天）

1. **创建 GraphScheduler**：
   - 从 `src/core/graph_policy.py` 提取调度逻辑
   - 实现 `Scheduler` 接口（`compute_priority`、`should_continue`）
   - 整合议程图和论点图谱的权重

2. **增强 ContextProvider**：
   - 更新 `TopologyProvider` 以支持议程图
   - 创建 `AgendaProvider` 提供议程状态
   - 增强 `PressureProvider` 以支持更细粒度的压力注入

### 6.4 Phase 3：配置和集成（1 天）

1. **更新配置文件**：
   - 修改 `config/modes/salon.yaml` 添加议程图配置
   - 确保其他模式配置不受影响

2. **集成测试**：
   - 测试 Salon 模式端到端流程
   - 验证图规划逻辑正常工作
   - 确保与 EDAS 架构兼容

### 6.5 Phase 4：回归测试和优化（1 天）

1. **回归测试**：
   - 确保 talk-graph 的核心功能在新架构下正常工作
   - 验证与旧系统的行为一致性

2. **性能优化**：
   - 优化 Projection 的状态计算
   - 减少不必要的状态序列化

---

## 七、风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| **Projection 状态序列化开销** | 频繁调用 `get_state()` 可能影响性能 | 使用缓存机制，只在事件变化时重新计算 |
| **议程图与论点图谱状态同步** | 两个 Projection 可能出现状态不一致 | 通过 EventStream 保证事件顺序，Projection 按顺序处理 |
| **GraphScheduler 复杂度过高** | 调度逻辑过于复杂，难以维护和测试 | 拆分为多个子策略，每个子策略独立测试 |
| **配置文件过于复杂** | Salon 模式的配置项过多 | 提供合理的默认值，简化常用配置 |

---

## 八、验收标准

| 标准 | 验证方式 |
|------|---------|
| **单元测试全绿** | `pytest tests/edas/ -v` |
| **Salon 模式端到端** | `python -m src.main --use-edas --mode salon --topic "自由意志"` 跑完整会话 |
| **图规划功能正常** | 验证议程推进、论点追踪、焦点调度正常工作 |
| **其他模式不受影响** | `pytest tests/ -v`（旧代码未修改） |
| **性能可接受** | 100 轮会话无明显性能下降 |

---

## 九、后续扩展

### 9.1 议程图的动态生成

当前议程图需要预先定义。后续可以：
- 使用 LLM 根据主题自动生成议程图
- 支持讨论中动态添加新节点
- 根据讨论热度自动调整探索策略

### 9.2 多模式混合

支持在一个会话中切换模式：
- 开始时使用 Salon 模式进行自由讨论
- 中间切换到 Debate 模式进行结构化辩论
- 最后切换到 Creative 模式进行总结创作

### 9.3 可视化支持

- 议程图可视化：显示讨论进度和覆盖度
- 论点图谱可视化：显示论点关系和状态
- 调度决策可视化：显示发言优先级和权重

---

## 十、VisibilityMiddleware 实现（补充）

### 10.1 可见性机制设计

根据 `multimodal-agent-os-design.md` 的要求，VisibilityMiddleware 是系统底层的可见性保障，不是某个模式的附加品。

#### 核心机制

```python
class VisibilityMiddleware:
    """可见性中间件，保障事件级可见性。"""

    @staticmethod
    def resolve_visibility(
        template: list[str],
        payload: dict,
        agent_id: str,
        team_state: dict | None = None
    ) -> list[str]:
        """将可见性模板解析为绝对 ID 列表。

        Event 存储的是解析结果，不是模板。
        这保证了：无论重放多少次，可见性都是一样的。
        """
        resolved = []
        for tag in template:
            if tag == "*":
                return ["*"]
            elif tag.startswith("team_"):
                team_id = tag[5:]
                if team_state:
                    resolved.extend(team_state.get_members(team_id))
            elif tag.startswith("{") and tag.endswith("}"):
                key = tag[1:-1]
                resolved.append(payload.get(key, agent_id))
            else:
                resolved.append(tag)
        return list(set(resolved))  # 去重

    @staticmethod
    def filter_events(events: list[Event], agent_id: str) -> list[Event]:
        """按可见性过滤事件列表。"""
        return [
            e for e in events
            if "*" in e.visible_to or agent_id in e.visible_to
        ]

    @staticmethod
    def filter_state(state: dict, agent_id: str) -> dict:
        """按可见性过滤状态（用于 Projection.get_state()）。"""
        # 默认不过滤，由各 Projection 自行实现可见性过滤
        return state
```

#### 可见性规则配置

```yaml
# config/modes/salon.yaml 中添加
visibility_rules:
  - event_type: "speak"
    visible_to: ["*"]  # 公开发言，所有人可见

  - event_type: "propose_thesis"
    visible_to: ["*"]

  - event_type: "rebuttal"
    visible_to: ["*"]

  - event_type: "extend"
    visible_to: ["*"]

  - event_type: "concede"
    visible_to: ["*"]

  - event_type: "ignore"
    visible_to: ["{agent_id}"]  # 只有自己知道选择了 ignore

  - event_type: "idle"
    visible_to: ["*"]
```

```yaml
# config/modes/murder_mystery.yaml 中添加
visibility_rules:
  - event_type: "speak"
    visible_to: ["*"]

  - event_type: "whisper"
    visible_to: ["{agent_id}", "{target_id}"]  # 参与双方可见

  - event_type: "search_room"
    visible_to: ["{agent_id}"]  # 只有搜索者自己看到结果

  - event_type: "show_evidence"
    visible_to: ["*"]  # 公开展示

  - event_type: "hide_evidence"
    visible_to: ["{agent_id}"]  # 只有自己知道藏了什么

  - event_type: "move_to"
    visible_to: ["*"]  # 公开移动

  - event_type: "accuse"
    visible_to: ["*"]  # 公开指控
```

#### 过滤时机

| 时机 | 位置 | 说明 |
|------|------|------|
| **生成时** | `AgentRuntime.execute()` | `resolve_visibility()` 将模板扁平化为绝对 ID 列表 |
| **组装时** | `ContextAssembler.assemble()` | 调用 `VisibilityMiddleware.filter_events()` 过滤不可见事件 |
| **投影时** | `Projection.on_event()` | 按可见性决定是否更新该 Agent 的视图 |
| **查询时** | `EventStream.query()` | 按调用者的身份过滤 |

---

## 十一、错误处理机制（补充）

### 11.1 异常处理策略

根据 `multimodal-agent-os-design.md` 的要求，区分主动 idle 和系统异常。

```python
class AgentRuntime:
    """Agent 执行时，处理各种异常情况。"""

    async def execute(self, agent_id: str, state: ModeState):
        try:
            # 1. 上下文组装
            context = self.context_assembler.assemble(
                agent_id, state, self.token_budget
            )

            # 2. 合法动作过滤
            available = self.action_space.get_available(agent_id, state)
            schema = self.action_space.to_llm_schema(available)

            # 3. LLM 选择动作（带重试）
            action = await self._call_llm_with_retry(context, schema, max_retries=2)

            # 4. 生成事件
            if action.type == "idle":
                # Agent 主动选择不行动（有游戏语义）
                event = Event(
                    id=generate_id(),
                    round=self.round,
                    agent_id=agent_id,
                    type="idle",
                    payload={},
                    visible_to=["*"],
                    timestamp=now(),
                )
            else:
                # Agent 执行动作
                event = Event(
                    id=generate_id(),
                    round=self.round,
                    agent_id=agent_id,
                    type="action",
                    payload=action.to_dict(),
                    visible_to=self._resolve_visibility(action, state),
                    timestamp=now(),
                )

            self.event_stream.append(event)

        except LLMTimeoutError:
            # LLM 超时 → 注入 SystemEvent（无游戏语义）
            logger.warning(f"Agent {agent_id} LLM timeout")
            event = Event(
                id=generate_id(),
                round=self.round,
                agent_id=agent_id,
                type="agent_timeout",
                payload={"reason": "LLM 超时"},
                visible_to=["*"],
                timestamp=now(),
            )
            self.event_stream.append(event)

        except LLMEmptyResponseError:
            # LLM 返回空 → 注入 SystemEvent
            logger.warning(f"Agent {agent_id} LLM empty response")
            event = Event(
                id=generate_id(),
                round=self.round,
                agent_id=agent_id,
                type="agent_timeout",
                payload={"reason": "LLM 返回空"},
                visible_to=["*"],
                timestamp=now(),
            )
            self.event_stream.append(event)

        except LLMAPIError as e:
            # LLM API 报错 → 注入 SystemEvent
            logger.error(f"Agent {agent_id} LLM API error: {e}")
            event = Event(
                id=generate_id(),
                round=self.round,
                agent_id=agent_id,
                type="agent_timeout",
                payload={"reason": f"LLM API 错误: {str(e)}"},
                visible_to=["*"],
                timestamp=now(),
            )
            self.event_stream.append(event)

        except Exception as e:
            # 其他异常 → 记录 error，注入 SystemEvent
            logger.error(f"Agent {agent_id} unexpected error: {e}", exc_info=True)
            event = Event(
                id=generate_id(),
                round=self.round,
                agent_id=agent_id,
                type="agent_timeout",
                payload={"reason": f"未知错误: {str(e)}"},
                visible_to=["*"],
                timestamp=now(),
            )
            self.event_stream.append(event)

    async def _call_llm_with_retry(
        self, context: str, schema: dict, max_retries: int = 2
    ) -> Action:
        """调用 LLM，带参数重试。"""
        for attempt in range(max_retries + 1):
            try:
                # Function Calling 输出
                raw_action = await self.llm.function_call(context, schema)

                # 参数验证
                if not self._validate_params(raw_action, schema):
                    if attempt < max_retries:
                        logger.warning(f"Invalid params, retry {attempt + 1}")
                        continue
                    else:
                        # 重试用尽，强制 idle
                        return Action(type="idle", params={})

                return Action.from_raw(raw_action)

            except LLMTimeoutError:
                if attempt < max_retries:
                    logger.warning(f"LLM timeout, retry {attempt + 1}")
                    continue
                else:
                    raise  # 重试用尽，抛出异常

        return Action(type="idle", params={})  # 兜底
```

### 11.2 idle vs agent_timeout 的区别

| 事件类型 | 含义 | 游戏语义 | 下游解读 |
|---------|------|---------|---------|
| `idle` | Agent 的 LLM 正常返回，但选择了"不行动" | 有 | 可被解读为"做贼心虚"、"无话可说" |
| `agent_timeout` | LLM 超时/报错/被限流，系统被迫跳过 | 无 | 下游知道这是技术问题，不影响博弈判断 |

### 11.3 Projection 异常处理

```python
class EventStream:
    """EventStream 在 append 时捕获 Projection 异常。"""

    def append(self, event: Event) -> None:
        """追加事件，通知所有 Projection。"""
        self._events.append(event)
        for proj in self._subscribers:
            try:
                proj.on_event(event)
            except Exception as e:
                # 捕获异常，记录日志，不影响 EventStream
                logger.error(
                    f"Projection {proj.projection_id} error processing event {event.id}: {e}",
                    exc_info=True
                )
                # 事件已 append，不可撤回（Event Sourcing 的核心约束）
```

---

## 十二、ConsistencyChecker 替代方案（补充）

### 12.1 EDAS v2 的设计修正

根据 `multimodal-agent-os-design.md` 的 2.3 节，EDAS v2 做了以下修正：

| v1 设计 | v2 修正 |
|---------|--------|
| ConsistencyChecker 用关键词匹配检查 Thought-Action 一致性 | **废弃关键词检查**，改为 Function Calling 强 schema 约束 |

### 12.2 Function Calling 强 Schema 约束

```python
class ActionSpace:
    """动作空间，通过 Function Calling 实现强 schema 约束。"""

    def to_llm_schema(self, available: list[ActionDef]) -> dict:
        """将合法动作列表转换为 Function Calling 的 JSON Schema。

        LLM 只能在这个 schema 内选择动作，从根源上保证：
        1. 动作类型合法（只能选 available 中的动作）
        2. 参数结构合法（符合 params_schema）
        3. Thought-Action 一致性（Function Calling 天然绑定）
        """
        functions = []
        for action in available:
            functions.append({
                "name": action.type,
                "description": action.description,
                "parameters": action.params_schema,
            })

        return {
            "functions": functions,
            "function_call": "auto",  # 让 LLM 自动选择函数
        }
```

### 12.3 可选的轻量校验

虽然 Function Calling 提供了强 schema 约束，但仍可添加轻量校验：

```python
class LightweightValidator:
    """轻量校验器，检查参数的业务逻辑合法性。"""

    def validate(self, action: Action, state: ModeState) -> tuple[bool, str | None]:
        """校验动作参数的业务逻辑。

        Returns:
            (is_valid, error_message)
        """
        # 示例：rebuttal 的 target 必须是存在的 Claim
        if action.type == "rebuttal":
            target_id = action.params.get("target")
            if not target_id:
                return False, "rebuttal 必须指定 target"
            if not self._claim_exists(target_id, state):
                return False, f"Claim {target_id} 不存在"

        # 示例：extend 的 target 必须是存在的 Claim
        if action.type == "extend":
            target_id = action.params.get("target")
            if not target_id:
                return False, "extend 必须指定 target"
            if not self._claim_exists(target_id, state):
                return False, f"Claim {target_id} 不存在"

        return True, None
```

---

## 十三、回归测试补充（补充）

### 13.1 已修复逻辑漏洞的回归测试

根据 `multimodal-agent-os-design.md` 的 7.3 节，需要验证 5 个已修复的逻辑漏洞不回归。

```python
# tests/edas/test_regression.py

class TestFixedBugsRegression:
    """已修复逻辑漏洞的回归测试。"""

    def test_indirect_defense(self):
        """间接捍卫：Agent A 反驳挑战者 B，间接捍卫了自己的 Claim。

        场景：
        1. Agent A 提出 Claim 1
        2. Agent B 反驳 Claim 1（Claim 2）
        3. Agent A 反驳 Claim 2（Claim 3）→ 间接捍卫 Claim 1

        预期：Claim 1 不应被标记为 ABANDONED
        """
        proj = ClaimGraphProjection()

        # Agent A 提出 Claim 1
        proj.on_event(speech_event("A", operation="thesis", content="自由意志存在"))
        claim_1 = proj.get_state().nodes[0]

        # Agent B 反驳 Claim 1
        proj.on_event(speech_event("B", operation="rebuttal", content="决定论反驳",
                                   responds_to=claim_1["id"]))

        # Agent A 反驳 Claim 2（间接捍卫 Claim 1）
        claim_2 = proj.get_state().nodes[1]
        proj.on_event(speech_event("A", operation="rebuttal", content="量子不确定性",
                                   responds_to=claim_2["id"]))

        # 推进轮次，检查 Claim 1 不应被标记为 ABANDONED
        for _ in range(5):
            proj.on_event(round_end_event())

        state = proj.get_state()
        claim_1_state = next(n for n in state.nodes if n["id"] == claim_1["id"])
        assert claim_1_state["status"] != "ABANDONED", "Claim 1 不应被标记为 ABANDONED（间接捍卫）"

    def test_active_to_challenged_transition(self):
        """ACTIVE → CHALLENGED 状态流转。

        场景：
        1. Agent A 提出 Claim 1（状态：UNCHALLENGED）
        2. Agent B 反驳 Claim 1 → 状态应变为 CHALLENGED

        预期：Claim 1 状态为 CHALLENGED
        """
        proj = ClaimGraphProjection()

        # Agent A 提出 Claim 1
        proj.on_event(speech_event("A", operation="thesis", content="自由意志存在"))
        claim_1 = proj.get_state().nodes[0]

        # Agent B 反驳 Claim 1
        proj.on_event(speech_event("B", operation="rebuttal", content="决定论反驳",
                                   responds_to=claim_1["id"]))

        state = proj.get_state()
        claim_1_state = next(n for n in state.nodes if n["id"] == claim_1["id"])
        assert claim_1_state["status"] == "CHALLENGED", "Claim 1 状态应为 CHALLENGED"

    def test_extension_to_active_transition(self):
        """EXTENSION → ACTIVE 状态流转。

        场景：
        1. Agent A 提出 Claim 1（状态：UNCHALLENGED）
        2. Agent B 扩展 Claim 1（Claim 2，type=EXTENSION）→ Claim 1 状态应变为 ACTIVE

        预期：Claim 1 状态为 ACTIVE
        """
        proj = ClaimGraphProjection()

        # Agent A 提出 Claim 1
        proj.on_event(speech_event("A", operation="thesis", content="自由意志存在"))
        claim_1 = proj.get_state().nodes[0]

        # Agent B 扩展 Claim 1
        proj.on_event(speech_event("B", operation="extend", content="相容论视角",
                                   responds_to=claim_1["id"]))

        state = proj.get_state()
        claim_1_state = next(n for n in state.nodes if n["id"] == claim_1["id"])
        assert claim_1_state["status"] == "ACTIVE", "Claim 1 状态应为 ACTIVE"

    def test_concession_marks_conceded(self):
        """CONCESSION 标记 CONCEDED。

        场景：
        1. Agent A 提出 Claim 1
        2. Agent B 反驳 Claim 1（Claim 2）
        3. Agent B 承认 Claim 1（Claim 3，type=CONCESSION）→ Claim 2 应被标记为 CONCEDED

        预期：Claim 2 状态为 CONCEDED
        """
        proj = ClaimGraphProjection()

        # Agent A 提出 Claim 1
        proj.on_event(speech_event("A", operation="thesis", content="自由意志存在"))
        claim_1 = proj.get_state().nodes[0]

        # Agent B 反驳 Claim 1
        proj.on_event(speech_event("B", operation="rebuttal", content="决定论反驳",
                                   responds_to=claim_1["id"]))
        claim_2 = proj.get_state().nodes[1]

        # Agent B 承认 Claim 1（CONCESSION）
        proj.on_event(speech_event("B", operation="concession", content="承认自由意志存在",
                                   responds_to=claim_1["id"]))

        state = proj.get_state()
        claim_2_state = next(n for n in state.nodes if n["id"] == claim_2["id"])
        assert claim_2_state["status"] == "CONCEDED", "Claim 2 状态应为 CONCEDED"

    def test_auto_prune_ignored_claims(self):
        """自动剪枝被忽略的 Claim。

        场景：
        1. Agent A 提出 Claim 1
        2. Agent B、C、D 都选择 ignore Claim 1（ignore_count >= 3）

        预期：Claim 1 状态应为 IGNORED
        """
        proj = ClaimGraphProjection()

        # Agent A 提出 Claim 1
        proj.on_event(speech_event("A", operation="thesis", content="自由意志存在"))
        claim_1 = proj.get_state().nodes[0]

        # Agent B、C、D 都选择 ignore
        for agent in ["B", "C", "D"]:
            proj.on_event(ignore_event(agent, target=claim_1["id"]))

        state = proj.get_state()
        claim_1_state = next(n for n in state.nodes if n["id"] == claim_1["id"])
        assert claim_1_state["status"] == "IGNORED", "Claim 1 状态应为 IGNORED（被忽略 3 次）"
```

---

## 十四、总结

本方案将 talk-graph 的图规划逻辑整合到 multi-mode 的可扩展架构中，实现了：

1. **逻辑复用**：保留了 AgendaGraph、ClaimGraph、GraphPolicy 的核心能力
2. **架构统一**：在 EDAS 的事件驱动框架下运行，保持可扩展性
3. **模式解耦**：图规划逻辑作为 Salon 模式的特化实现，不污染通用架构

通过这种整合，系统既具备了 talk-graph 的图规划能力，又具备了 multi-mode 的可扩展性，为未来的模式扩展和功能增强奠定了基础。
