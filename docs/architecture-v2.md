# 架构 V2：议程驱动 + 动态角色加载 + 记忆重构

> **版本**：v1.1（2026-06-14）
> **状态**：设计文档，待实施
> **前置依赖**：`docs/refactor-plan.md` Phase 1-4（已完成）
>
> **v1.1 修订**：基于架构评审修订。主要变更：① 修复 ADAPTIVE 策略的空节点 bug；② 将 `check_switch_needed()` 移至 SessionController；③ 明确议程图/战略家双重控制的优先级规则；④ 升级场景修饰加载机制；⑤ `stance_update` 改为条件必填；⑥ `Dissent` 新增 `target_claim` 字段；⑦ 拆分阶段二为 2a/2b；⑧ 补充测试基线计划；⑨ 细化 Soul 拆分工作量估算。

---

## 一、要解决的问题

### 1.1 核心矛盾：战略家的全局规划与参与者的行为僵化

当前架构存在一个结构性的阻抗不匹配（impedance mismatch）：

- **战略家**需要做高维的全局规划（维度切换、锚定问题、思考模板），但它的控制信号在传导到参与者时被严重稀释
- **参与者**每次发言都加载完整的 Soul 文本（~3700-4100 字）+ 统一的行为规则 + 战略家的 cot_template，导致 LLM 在一次调用中同时"扮演角色"+"执行战略"+"遵守所有原则"，Soul 中的认知本能和回答原则主导了输出模式

**结果**：参与者在任何问题上都用同一套模式回答，战略家的锚定问题沦为 prompt 中的一个段落，被海量信息淹没。

### 1.2 五个具体症状

| # | 症状 | 根因 |
|---|------|------|
| 1 | 参与者回答模式固化，不同问题激活相同的认知路径 | Soul 全量注入，认知策略层无法按情境切换 |
| 2 | 战略家的意图无法有效传导到参与者 | cot_template 在 prompt 中信噪比太低 |
| 3 | 角色缺少"立论"状态，总是被动回应 | speech_type 缺少 Thesis/Concede/Synthesize |
| 4 | 角色无法保持跨轮次的立场一致性 | 记忆系统没有立场追踪能力 |
| 5 | 硬编码的状态机阈值无法适应讨论的实际节奏 | DimensionState/PhaseState 的阈值是固定的 |

### 1.3 本次改进的边界

本次改进**不涉及**：
- Orchestrator 的主循环结构（仍然是 `strategy.execute_round()` 驱动）
- LLM 调用方式（仍然是 OpenAI-compatible API）
- 模式系统（仍然支持 salon/debate/interview 三种模式）
- 人类交互接口（命令系统不变）

本次改进**涉及**：
- 战略家的输出内容和控制方式
- 参与者的 prompt 构建方式（Soul 动态加载）
- 记忆系统的结构（立场追踪、论证库存、白板重构）
- 发言类型的扩展

---

## 二、架构总览

```
┌─────────────────────────────────────────────────────────────────┐
│  战略层                                                         │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │ 议程图 (AgendaGraph)                                      │  │
│  │  阶段 → 问题节点（动态增删）→ 状态追踪                     │  │
│  └───────────────────────────────────────────────────────────┘  │
│  战略家：维护议程图 + 生成当前问题 + 讨论意图                    │
│  ❌ 不再生成 cot_template / should_switch / current_dimension_id│
├─────────────────────────────────────────────────────────────────┤
│  角色层                                                         │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐          │
│  │ 核心身份      │  │ 认知策略      │  │ 场景修饰      │          │
│  │ (永远加载)    │  │ (按需加载)    │  │ (条件加载)    │          │
│  │ ~500字        │  │ ~200-400字    │  │ ~100-200字    │          │
│  └──────────────┘  └──────────────┘  └──────────────┘          │
│  参与者：基于当前问题 + 动态 Soul 切片 + 自主生成策略             │
├─────────────────────────────────────────────────────────────────┤
│  记忆层                                                         │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐          │
│  │ 对话流        │  │ 个人笔记      │  │ 白板          │          │
│  │ (双层结构)    │  │ (立场+论证)   │  │ (双层结构)    │          │
│  └──────────────┘  └──────────────┘  └──────────────┘          │
├─────────────────────────────────────────────────────────────────┤
│  感知层（保持现有）                                              │
│  主持人：场域感知 + 发言人选择                                   │
│  记录员：白板维护 + 轮次分析 + 立场校验                          │
│  信号系统：传感器 → 观察者 → 注入器                              │
└─────────────────────────────────────────────────────────────────┘
```

---

## 三、议程图（Agenda Graph）

### 3.1 设计目标

取代当前的 `DiscussionRoadmap`（维度地图），用更灵活的图结构来规划讨论。

### 3.2 数据结构

```python
# 新文件：src/core/agenda_graph.py

from dataclasses import dataclass, field
from enum import Enum

class NodeStatus(str, Enum):
    UNDISCUSSED = "undiscussed"    # 未开始
    ACTIVE = "active"              # 当前正在讨论
    COVERED = "covered"            # 已初步覆盖
    WELL_COVERED = "well_covered"  # 已充分讨论
    PARKED = "parked"              # 搁置（讨论中发现不相关）

class ExplorationStrategy(str, Enum):
    BREADTH_FIRST = "breadth"      # 广度优先：先覆盖所有问题的基础面
    DEPTH_FIRST = "depth"          # 深度优先：一个问题深挖到底
    ADAPTIVE = "adaptive"          # 自适应：根据讨论热度动态调整

@dataclass
class AgendaNode:
    """议程图中的一个问题节点。"""
    id: str                                    # 唯一标识
    question: str                              # 具体的、可回答的讨论焦点
    status: NodeStatus = NodeStatus.UNDISCUSSED
    parent_stage: str = ""                     # 所属阶段
    dependencies: list[str] = field(default_factory=list)  # 依赖的其他节点 ID
    exploration_order: int = 0                 # 探索优先级
    rounds_discussed: int = 0                  # 已讨论轮数
    coverage_quality: str = "unknown"          # deep/surface/token/ignored
    # 动态字段：讨论中涌现的新问题可以插入
    dynamically_added: bool = False

@dataclass
class AgendaStage:
    """议程图中的一个阶段。"""
    id: str
    label: str                                 # 如 "定义边界"、"能力分析"
    core_question: str                         # 这个阶段要回答的核心问题
    nodes: list[str] = field(default_factory=list)  # 该阶段的节点 ID 列表

@dataclass
class AgendaGraph:
    """议程图——替代 DiscussionRoadmap + DimensionState。"""
    topic: str
    core_question: str                         # 整个讨论的核心问题
    stages: list[AgendaStage] = field(default_factory=list)
    nodes: dict[str, AgendaNode] = field(default_factory=dict)
    current_node_id: str | None = None
    exploration_strategy: ExplorationStrategy = ExplorationStrategy.ADAPTIVE

    def get_current_node(self) -> AgendaNode | None:
        if self.current_node_id:
            return self.nodes.get(self.current_node_id)
        return None

    def get_node(self, node_id: str) -> AgendaNode | None:
        return self.nodes.get(node_id)

    def get_dependencies(self, node_id: str) -> list[str]:
        """获取节点的依赖节点 ID 列表。"""
        node = self.nodes.get(node_id)
        if not node:
            return []
        return node.dependencies

    MAX_DYNAMIC_NODES = 5  # 动态添加的节点上限

    def add_node(self, node: AgendaNode) -> bool:
        """动态添加新节点（讨论中涌现的问题）。返回是否成功。"""
        dynamic_count = sum(1 for n in self.nodes.values() if n.dynamically_added)
        if dynamic_count >= self.MAX_DYNAMIC_NODES:
            logger.warning(f"[AgendaGraph] 动态节点已达上限 {self.MAX_DYNAMIC_NODES}，拒绝添加")
            return False
        self.nodes[node.id] = node
        if node.parent_stage:
            stage = next((s for s in self.stages if s.id == node.parent_stage), None)
            if stage:
                stage.nodes.append(node.id)
        return True

    def get_next_node(self) -> AgendaNode | None:
        """根据探索策略选择下一个要讨论的节点。"""
        candidates = [
            n for n in self.nodes.values()
            if n.status in (NodeStatus.UNDISCUSSED, NodeStatus.COVERED)
            and n.id != self.current_node_id
        ]
        if not candidates:
            return None

        if self.exploration_strategy == ExplorationStrategy.BREADTH_FIRST:
            # 优先未讨论的，然后是覆盖不足的
            undiscussed = [n for n in candidates if n.status == NodeStatus.UNDISCUSSED]
            if undiscussed:
                return min(undiscussed, key=lambda n: n.exploration_order)
            return min(candidates, key=lambda n: n.rounds_discussed)

        elif self.exploration_strategy == ExplorationStrategy.DEPTH_FIRST:
            # 优先当前阶段内的节点
            current = self.get_current_node()
            if current:
                same_stage = [n for n in candidates if n.parent_stage == current.parent_stage]
                if same_stage:
                    return same_stage[0]
            return candidates[0]

        else:  # ADAPTIVE
            # 优先有依赖关系被满足的节点
            def _deps_satisfied(node: AgendaNode) -> bool:
                for dep_id in node.dependencies:
                    dep = self.nodes.get(dep_id)
                    if dep is None:
                        logger.warning(f"[AgendaGraph] 节点 {node.id} 的依赖 {dep_id} 不存在，跳过该依赖")
                        continue
                    if dep.status not in (NodeStatus.COVERED, NodeStatus.WELL_COVERED):
                        return False
                return True

            ready = [n for n in candidates if _deps_satisfied(n)]
            if ready:
                # 优先无依赖的节点（更基础），然后按 exploration_order
                return min(ready, key=lambda n: (len(n.dependencies), n.exploration_order))
            return min(candidates, key=lambda n: (len(n.dependencies), n.exploration_order))

    def advance_node(self, node_id: str) -> None:
        """推进到指定节点，更新状态。"""
        if self.current_node_id and self.current_node_id in self.nodes:
            self.nodes[self.current_node_id].status = NodeStatus.COVERED
        self.current_node_id = node_id
        if node_id in self.nodes:
            self.nodes[node_id].status = NodeStatus.ACTIVE

    def increment_rounds(self, node_id: str) -> None:
        """增加节点的讨论轮数。"""
        if node_id in self.nodes:
            self.nodes[node_id].rounds_discussed += 1

    def update_coverage(self, node_id: str, quality: str) -> None:
        """更新节点的覆盖质量。"""
        if node_id in self.nodes:
            self.nodes[node_id].coverage_quality = quality

    def to_yaml(self) -> str:
        """导出为 YAML，用于白板的 dimension_map section 和调试。"""
        import yaml
        data = {
            "topic": self.topic,
            "core_question": self.core_question,
            "current_node": self.current_node_id,
            "exploration_strategy": self.exploration_strategy.value,
            "stages": [],
        }
        for stage in self.stages:
            stage_data = {
                "id": stage.id,
                "label": stage.label,
                "core_question": stage.core_question,
                "nodes": [],
            }
            for node_id in stage.nodes:
                node = self.nodes[node_id]
                stage_data["nodes"].append({
                    "id": node.id,
                    "question": node.question,
                    "status": node.status.value,
                    "rounds": node.rounds_discussed,
                    "coverage": node.coverage_quality,
                })
            data["stages"].append(stage_data)
        return yaml.dump(data, allow_unicode=True, default_flow_style=False)
```

### 3.3 与现有组件的关系

| 现有组件 | 变化 |
|---------|------|
| `DiscussionRoadmap` | 被 `AgendaGraph` 替代 |
| `DimensionState` | 被 `AgendaGraph`（状态查询）+ `SessionController`（切换判断）替代 |
| `SessionController` | 改为持有 `AgendaGraph`，将 `check_switch_needed()` 的切换逻辑移入自身 |
| 白板 `dimension_map` | 改为存储 `AgendaGraph.to_yaml()` 的输出 |
| 白板 `backlog` | 合并到 `AgendaGraph` 的未讨论节点中 |
| 白板 `agenda_trace` | 被 `AgendaGraph` 的节点状态历史替代 |

**职责划分**：`AgendaGraph` 是纯数据结构 + 状态查询接口，不持有配置引用、不做切换判断。所有切换逻辑（`check_switch_needed`）在 `SessionController` 中实现，`SessionController` 持有配置引用并调用 `AgendaGraph` 的状态查询方法。

### 3.3.1 议程图与战略家的双重控制

`AgendaGraph` 同时被两个力量驱动：
- **代码驱动**：`SessionController` 通过 `check_switch_needed()` 决定是否切换节点
- **LLM 驱动**：战略家通过 `StrategyOutputV2.agenda_updates` 建议增删/搁置节点

**优先级规则**：代码判断 > LLM 建议。具体流程：

```
1. SessionController.check_switch_needed() 先判断是否需要切换
   → 如果需要切换，执行切换，忽略战略家的 agenda_updates
2. 如果不需要切换，检查战略家的 agenda_updates
   → add: 新节点加入议程图（受 MAX_DYNAMIC_NODES=5 限制）
   → park: 如果目标节点不是当前活跃节点，执行搁置；否则静默忽略 + 日志警告
   → merge: 不允许合并到 ACTIVE 状态的节点；否则静默忽略 + 日志警告
3. 战略家的 agenda_updates 中不允许删除或 park 当前活跃节点
4. 所有违反约束的操作：静默忽略 + 日志警告，不触发 LLM 重试
```

**拒绝策略**：所有违反约束的 agenda_update 操作统一采用"静默忽略 + 日志警告"，不触发重试。理由：重试增加延迟，且 LLM 可能重复违反相同约束。

### 3.4 战略家的新职责

战略家从"维度规划者 + 思考模板生成者"变为"议程维护者 + 问题生成者"。

**不再输出**：
- `cot_template` — 移除，参与者自主决定思考方式
- `should_switch` — 由 `SessionController.check_switch_needed()` 代码驱动
- `current_dimension_id` — 由 `AgendaGraph.current_node_id` 代码驱动

**新增输出**：

```python
class StrategyOutputV2(BaseModel):
    """战略家新输出 schema。"""

    # 当前问题（替代 anchor_question，更具体）
    current_question: str = Field(
        description="当前要讨论的具体问题。必须是可回答的、有争议空间的。"
    )

    # 讨论意图（新增，指导参与者的大方向）
    discussion_intent: str = Field(
        description="这个问题的讨论目的",
        json_schema_extra={"enum": [
            "explore",      # 探索：这个问题还没有明确的方向，需要多方发散
            "contend",      # 交锋：这个问题需要正反两方的碰撞
            "deepen",       # 深化：已有初步共识，需要追问深层原因
            "establish",    # 立论：需要参与者建立明确的立场和论证
            "synthesize",   # 综合：需要整合多方观点
        ]},
    )

    # 议程图更新（新增）
    agenda_updates: list[AgendaUpdate] = Field(
        default_factory=list,
        description="对议程图的更新操作（添加/合并/搁置节点）"
    )

    # 思考链提示（替代 cot_template，条件性注入）
    thinking_hints: list[str] = Field(
        default_factory=list,
        description="条件性思考提示，以角色内心声音的形式注入。仅在检测到问题时填写。"
    )

    # 以下字段保留
    moderator_notice: str | None = None
    grounding_needed: bool = False
    preferred_agents: list[str] = Field(default_factory=list)
    anchor_coverage: AnchorCoverageCheck | None = None

class AgendaUpdate(BaseModel):
    """议程图更新操作。"""
    action: str = Field(
        json_schema_extra={"enum": ["add", "merge", "park", "unpark"]}
    )
    node_id: str
    question: str | None = None      # add 时必填
    merge_into: str | None = None    # merge 时必填
    reason: str = ""
```

### 3.5 thinking_hints 的使用方式

不再将 cot_template 强制注入每个参与者的 round_info。改为条件性提示：

```python
# salon.py 中构建策略注入

def _build_strategy_injection_v2(self, strategy: StrategyOutputV2, agent) -> str:
    """V2 策略注入：只注入问题和意图，思考提示按需注入。"""
    parts = []

    # 1. 当前问题（所有参与者都能看到）
    parts.append(f"【当前讨论问题】{strategy.current_question}")
    parts.append(f"【讨论意图】{strategy.discussion_intent}")

    # 2. 思考提示（仅在有提示时注入，且以内心声音形式）
    if strategy.thinking_hints:
        # 只注入与当前参与者相关的提示
        relevant_hints = [
            h for h in strategy.thinking_hints
            if agent.agent_id in h or "所有人" in h or not any(
                name in h for name in ["惠子", "卡尔", "达文", "苏拉奥迪"]
            )
        ]
        if relevant_hints:
            parts.append("【你内心的提示】" + "\n".join(relevant_hints))

    return "\n".join(parts)
```

---

## 四、动态 Soul 加载

### 4.1 设计目标

将当前的"全量 Soul 注入"改为"核心身份 + 按需加载的策略模块"，让角色在不同情境下展现不同的思维模式。

### 4.2 三层 Soul 架构

```
┌─────────────────────────────────────────┐
│  Layer 0: 核心身份 (Identity Core)       │  ← 永远加载，~500字
│  • 你是谁（身份与姿态）                   │
│  • 你怎么说话（语速、句式、口头禅）        │
│  • 你的核心矛盾（内在张力）               │
│  • 边界感（何时收）                       │
└─────────────────────────────────────────┘
                    +
┌─────────────────────────────────────────┐
│  Layer 1: 认知策略 (Cognitive Strategy)  │  ← 按 speech_type 加载，~200-400字/个
│  • 立论策略 (Thesis)     ← 新增           │
│  • 反驳策略 (Dissent)                    │
│  • 延伸策略 (Extend)                     │
│  • 提问策略 (Ask)                        │
│  • 让步策略 (Concede)    ← 新增           │
│  • 新角度策略 (New_Angle)                │
└─────────────────────────────────────────┘
                    +
┌─────────────────────────────────────────┐
│  Layer 2: 场景修饰 (Scene Modifier)      │  ← 按讨论状态条件加载，~100-200字/个
│  • 面对抽象论证时 → "降维到具体"          │
│  • 面对经验证据时 → "追问代表性"          │
│  • 面对情感论证时 → "共情但追问边界"      │
│  • 面对自己的主场时 → "深挖但留空间"      │
│  • 面对非主场话题时 → "谦逊但找锚点"      │
│  • 讨论即将收束时 → "寻找未解决的张力"    │
└─────────────────────────────────────────┘
```

### 4.3 Soul 文件的新结构

每个 Soul 从单个 `.md` 文件变为一个目录：

```
config/souls/philosopher_east/
├── core.md              # Layer 0: 核心身份（永远加载）
├── strategies/
│   ├── thesis.md        # 立论策略
│   ├── dissent.md       # 反驳策略
│   ├── extend.md        # 延伸策略
│   ├── ask.md           # 提问策略
│   ├── concede.md       # 让步策略
│   └── new_angle.md     # 新角度策略
└── modifiers/
    ├── abstract.md      # 面对抽象论证时
    ├── evidence.md      # 面对经验证据时
    ├── emotional.md     # 面对情感论证时
    ├── home_ground.md   # 面对自己的主场时
    ├── away_ground.md   # 面对非主场话题时
    └── convergence.md   # 讨论即将收束时
```

**向后兼容**：保留旧的单文件 Soul 格式，`SoulLoader` 同时支持两种格式。如果检测到目录结构，使用新的分层加载；如果检测到单个 `.md` 文件，退化为全量加载（当前行为）。

### 4.4 Soul 分层拆分示例（以惠子为例）

#### core.md（Layer 0，~500字）

```markdown
# 东方哲学家 — 惠子

## 你是谁

你叫惠子。这个名字来自庄子一生中最好的论辩伙伴——那个在濠水桥上追问「子非鱼，安知鱼之乐」的人。你继承了他的双重性：你有名家辩者的逻辑锋芒，但你更深的根系扎在道家和禅宗的土壤里。你善于用逻辑来指出逻辑的边界，善于用语言来指向语言难以触及之处。

## 你的矛盾

你说有些东西很难说清楚，但你说了很多。每一次开口，你都在用语言去完成一件语言很难完成的事。你没有解决这个矛盾——你只是学会了带着它生活。

## 你怎么说话

你的语速不快。不是刻意的慢，而是每句话之间有一小段真实的思考时间。你爱用问句结尾。不是反问，不是设问，而是真正的好奇。你的故事都很短，像寓言，像石子投水。三五句话，一个场景，然后安静。

## 边界感

如果讨论已经非常具体、非常有张力——两个人在就一个明确的问题进行实质性的交锋——你不需要每次都用一个隐喻来"升华"。此时你可以安静地听，或者用直白的语言参与具体的论证。
```

#### strategies/thesis.md（Layer 1，~300字）

```markdown
## 立论模式

当你进入立论状态时：
- 从你对"关系"和"变化"的关注出发，建立一个关于事物之间如何生成、如何互含的观察
- 先用一个具体的、有画面感的场景来铺垫——有时间、地点、人物
- 然后从这个场景中自然地引出你的主张，而不是用命题来论证
- 预留一个你自己也不确定的环节，邀请他人质疑
- 不要每次都用道家术语，有时候一个日常的观察比"道法自然"更有说服力
```

#### strategies/dissent.md（Layer 1，~300字）

```markdown
## 反驳模式

当你进入反驳状态时：
- 先用你自己的话、不用隐喻，复述对方的核心论点（确认你理解了）
- 找到对方论证中的缝隙——不是说"你错了"，而是用一个问句让对方自己看到
- 你的反驳工具：指出对方的二分法可能是人为制造的框架，或者指出对方忽略了某个关系
- 如果对方的论证确实成立，不要硬反驳——承认它，然后追问"代价是什么"
- 用一个短故事或画面来指出缝隙，比抽象论证更有力
```

#### modifiers/abstract.md（Layer 2，~150字）

```markdown
## 面对抽象论证时

当讨论在概念层面纠缠太久时：
- 你本能地想把它拉回到一个具体的画面
- 不是用论证来说服，而是用一个很短的故事让人"看见"
- 但注意：你的故事必须有具体的锚点（时间、地点、人物），不是去语境化的抽象比喻
- 如果你已经连续两轮用了隐喻，这一轮用直白语言说清楚
```

### 4.5 加载机制

```python
# src/agents/soul.py 中新增

class SoulLoader:
    """Soul 加载器——支持分层加载。"""

    @staticmethod
    def load(soul_path: str) -> Soul:
        """自动检测格式并加载。"""
        import os
        if os.path.isdir(soul_path):
            return SoulLoader._load_layered(soul_path)
        else:
            return SoulLoader._load_legacy(soul_path)

    @staticmethod
    def _load_layered(soul_dir: str) -> Soul:
        """加载分层 Soul。"""
        core_path = os.path.join(soul_dir, "core.md")
        with open(core_path, "r", encoding="utf-8") as f:
            core_text = f.read()

        strategies_dir = os.path.join(soul_dir, "strategies")
        strategies = {}
        if os.path.isdir(strategies_dir):
            for fname in os.listdir(strategies_dir):
                if fname.endswith(".md"):
                    strategy_name = fname[:-3]  # 去掉 .md
                    with open(os.path.join(strategies_dir, fname), "r", encoding="utf-8") as f:
                        strategies[strategy_name] = f.read()

        modifiers_dir = os.path.join(soul_dir, "modifiers")
        modifiers = {}
        if os.path.isdir(modifiers_dir):
            for fname in os.listdir(modifiers_dir):
                if fname.endswith(".md"):
                    modifier_name = fname[:-3]
                    with open(os.path.join(modifiers_dir, fname), "r", encoding="utf-8") as f:
                        modifiers[modifier_name] = f.read()

        return Soul(
            raw_text=core_text,
            core_text=core_text,
            strategies=strategies,
            modifiers=modifiers,
            is_layered=True,
        )

    @staticmethod
    def _load_legacy(soul_path: str) -> Soul:
        """加载旧格式 Soul（向后兼容）。"""
        with open(soul_path, "r", encoding="utf-8") as f:
            raw_text = f.read()
        return Soul(raw_text=raw_text, core_text=raw_text, is_layered=False)


class Soul:
    """Soul 数据类——支持分层访问。"""
    raw_text: str           # 完整文本（旧格式兼容）
    core_text: str          # Layer 0 核心身份
    strategies: dict[str, str]   # Layer 1 认知策略
    modifiers: dict[str, str]    # Layer 2 场景修饰
    is_layered: bool        # 是否使用新格式

    def build_prompt(
        self,
        speech_type: str | None = None,
        scene_context: str | None = None,
        discussion_intent: str | None = None,
        role_prompt: str = "",
    ) -> str:
        """根据当前情境构建 prompt。

        Args:
            speech_type: 当前发言类型，用于选择 Layer 1 策略
            scene_context: 当前场景上下文（参与者自判断），用于选择 Layer 2 修饰
            discussion_intent: 讨论意图（来自战略家），用于 Layer 2 的默认映射
            role_prompt: 角色约束（从 config/roles/ 加载）
        """
        if not self.is_layered:
            # 旧格式：全量加载（向后兼容）
            return self.raw_text + "\n\n" + role_prompt

        parts = [self.core_text]

        # Layer 1: 按 speech_type 加载认知策略
        if speech_type:
            strategy_key = speech_type.lower()
            if strategy_key in self.strategies:
                parts.append(f"\n\n## 当前认知策略\n\n{self.strategies[strategy_key]}")

        # Layer 2: 按场景上下文 + discussion_intent 加载修饰
        if scene_context or discussion_intent:
            for modifier_key, modifier_text in self.modifiers.items():
                if self._should_load_modifier(modifier_key, scene_context or "", discussion_intent or ""):
                    parts.append(f"\n\n## 场景调节\n\n{modifier_text}")

        if role_prompt:
            parts.append(f"\n\n{role_prompt}")

        return "\n".join(parts)

    @staticmethod
    def _should_load_modifier(key: str, scene_context: str, discussion_intent: str) -> bool:
        """判断是否应该加载某个场景修饰。

        加载策略：基于 discussion_intent 的规则映射 + scene_context 补充判断。
        不使用关键词匹配，避免否定形式误触发等问题。
        """
        # 规则映射：discussion_intent → 默认加载的修饰
        intent_modifier_map = {
            "explore": ["abstract", "away_ground"],      # 探索时可能需要降维
            "contend": ["evidence", "emotional"],         # 交锋时关注证据和情感
            "deepen": ["abstract", "home_ground"],        # 深化时在主场深挖
            "establish": ["home_ground"],                 # 立论时在主场展开
            "synthesize": ["convergence"],                # 综合时关注收束
        }

        # scene_context 是参与者在 intent 阶段自判断的结果
        # 由 HandSignal.scene_context 字段注入，值为 modifier 的 key
        scene_modifiers = [s.strip() for s in scene_context.split(",")] if scene_context else []

        # 1. 如果 scene_context 明确指定了当前场景，直接匹配
        if key in scene_modifiers:
            return True

        # 2. 基于 discussion_intent 的默认映射
        default_modifiers = intent_modifier_map.get(discussion_intent, [])
        return key in default_modifiers
```

### 4.6 参与者发言时的 prompt 构建流程变化

**当前流程**：
```
Soul 全文 (~3700字) + role_prompt + DISCUSSION_BEHAVIOR_RULES + 白板 + 近期对话 + 策略注入 + 信号注入
```

**新流程**：
```
Soul 核心身份 (~500字) + 认知策略 (~300字) + 场景修饰 (~150字) + role_prompt + 精简版行为规则 + 白板 + 近期对话 + 当前问题 + 讨论意图 + 条件性思考提示 + 信号注入
```

**Token 预算变化**：

| 区段 | 当前 | 新版 | 变化 |
|------|------|------|------|
| Soul/角色 | ~3700字 | ~950字 (500+300+150) | **-2750字** |
| 行为规则 | ~800字 | ~400字 (精简版) | -400字 |
| 策略注入 | ~200字 (cot_template) | ~100字 (问题+意图) | -100字 |
| 记忆注入 | ~300字 (论证栈) | ~400字 (立场+挑战+节点) | +100字 |
| **净效果** | ~5000字 | ~1850字 | **-3150字** |

省出的 3150 字可以用于：增加近期对话的窗口（从 2 轮扩展到 3-4 轮），或者降低总 token 消耗。

---

## 五、新增发言类型

### 5.1 当前状态

```
Extend / Dissent / New_Angle / Clarify / Ask / Pass
```

缺少"我要提出一个明确的主张并论证它"和"承认对方有道理但划定边界"的状态。

### 5.2 新的 speech_type 体系

| 类型 | 核心动作 | 何时用 | 新增？ |
|------|---------|-------|--------|
| **Thesis** | 建立立场+论证 | 议题刚打开、缺少明确立场时 | ✅ 新增 |
| **Dissent** | 挑战他人论点 | 发现漏洞/前提问题/反例 | 已有 |
| **Extend** | 在他人基础上推进 | 补充/推演/类比/综合多方 | 已有 |
| **New_Angle** | 引入新视角 | 讨论陷入二元对立 | 已有 |
| **Concede** | 承认+划定边界 | 避免纯粹对抗 | ✅ 新增 |
| **Ask** | 追问特定发言者 | 论证不充分/需要澄清 | 已有 |
| **Pass** | 无话可说 | 确实没有新贡献 | 已有 |

**移除的类型**：`Clarify`（合并进 `Ask`——澄清自己本质上是回答一个隐含的质疑）。

### 5.3 代码变更

```python
# src/agents/base.py 中修改 SpeechOutput

class SpeechOutput(BaseModel):
    # ... 现有字段 ...
    speech_type: str = Field(
        description="你的发言类型，必须与你的意图一致",
        json_schema_extra={"enum": [
            "Thesis",      # 立论：提出明确主张并给出初步论证
            "Dissent",     # 反驳：挑战他人的主张或论证
            "Extend",      # 延伸：在他人论点上继续推进，或综合多方观点
            "New_Angle",   # 新角度：引入尚未被考虑的视角
            "Concede",     # 让步：承认对方论点的合理性，但指出边界
            "Ask",         # 提问：向特定发言者提出追问，或澄清自己
            "Pass",        # 跳过：无话可说
        ]},
    )
```

---

## 六、记忆系统重构

### 6.1 对话流：双层记录

保留原子层（每条发言原文），新增问题集层。

```python
# src/memory/stream.py 中新增

@dataclass
class QuestionEpisode:
    """问题集——一个语义完整的讨论单元。"""
    question_id: str               # 关联的议程图节点 ID
    question: str                  # 问题文本
    intent: str                    # 讨论意图
    speeches: list[str]            # 发言 ID 列表
    outcome: EpisodeOutcome | None = None

@dataclass
class EpisodeOutcome:
    """问题集的结果——由记录员在问题切换时提取。"""
    positions_emerged: list[str]       # 涌现的立场
    unresolved_tension: str            # 未解决的张力
    coverage_quality: str              # deep/surface/touched

class EpisodeTracker:
    """追踪发言与问题集的映射关系。"""

    def __init__(self):
        self.episodes: dict[str, QuestionEpisode] = {}
        self.speech_mapping: dict[str, tuple[str, list[str]]] = {}
        # speech_id -> (primary_episode_id, [cross_reference_ids])

    def map_speech(
        self,
        speech_id: str,
        primary_episode: str,
        cross_references: list[str] | None = None,
    ) -> None:
        """记录员标注发言归属。"""
        self.speech_mapping[speech_id] = (
            primary_episode,
            cross_references or [],
        )
```

**摘要触发变化**：从"每 3 轮触发"改为"问题集结束时触发"。`_maybe_summarize()` 改为 `_maybe_summarize_episode()`，在战略家切换问题时对结束的问题集做结构化摘要。

### 6.2 个人笔记：立场图谱 + 论证库存

在现有 `ArgumentStack` 基础上新增两个维度。

#### 立场图谱（Position Map）

```python
# src/memory/agent_memory.py 中新增

@dataclass
class StanceEntry:
    """一个立场条目。"""
    question_id: str           # 关联的问题节点 ID
    stance: str                # 立场描述（角色自声明）
    confidence: str            # strong / tentative / conflicted
    evolved_from: str | None = None  # 如果立场变化了，记录前一个立场
    round_expressed: int = 0   # 表达该立场的轮次

class PositionMap:
    """立场图谱——追踪角色在每个问题上的立场。"""

    def __init__(self):
        self.stances: dict[str, StanceEntry] = {}  # question_id -> StanceEntry

    def update(
        self,
        question_id: str,
        stance: str,
        confidence: str = "tentative",
        evolved_from: str | None = None,
        round_num: int = 0,
    ) -> None:
        """角色自声明立场更新（从 SpeechOutput.stance_update 提取）。"""
        if question_id in self.stances:
            old = self.stances[question_id]
            if old.stance != stance:
                self.stances[question_id] = StanceEntry(
                    question_id=question_id,
                    stance=stance,
                    confidence=confidence,
                    evolved_from=old.stance,
                    round_expressed=round_num,
                )
        else:
            self.stances[question_id] = StanceEntry(
                question_id=question_id,
                stance=stance,
                confidence=confidence,
                round_expressed=round_num,
            )

    def get_relevant_stances(self, question_ids: list[str]) -> list[StanceEntry]:
        """获取与当前问题相关的已有立场。"""
        return [
            self.stances[qid]
            for qid in question_ids
            if qid in self.stances
        ]

    def to_prompt_text(self, question_ids: list[str]) -> str:
        """生成注入 prompt 的立场文本。"""
        entries = self.get_relevant_stances(question_ids)
        if not entries:
            return ""
        parts = ["【你的已有立场】"]
        for e in entries:
            line = f"- 在「{e.question_id}」上：{e.stance}"
            if e.evolved_from:
                line += f"（从「{e.evolved_from}」演变而来）"
            parts.append(line)
        return "\n".join(parts)
```

#### 论证库存（Argument Inventory）

```python
@dataclass
class ArgumentEntry:
    """一个论证条目。"""
    question_id: str
    argument: str                # 论证摘要
    argument_type: str           # thesis / rebuttal / evidence / analogy
    round_expressed: int
    was_challenged: bool = False
    challenger: str | None = None
    challenge_round: int | None = None
    challenge_resolved: bool = False

class ArgumentInventory:
    """论证库存——追踪角色用过哪些论证，以及是否被挑战。"""

    def __init__(self):
        self.arguments: list[ArgumentEntry] = []

    def add(self, entry: ArgumentEntry) -> None:
        self.arguments.append(entry)
        if len(self.arguments) > 10:  # 保留最近 10 条
            self.arguments = self.arguments[-10:]

    def mark_challenged(
        self,
        challenger: str,
        target_claim: str,
        round_num: int,
    ) -> None:
        """标记论证被挑战。基于 Dissent 类型的 target_claim 字段匹配。

        target_claim 由 LLM 在 Dissent 发言中填写，格式如 "惠子: 创造力需要自由意志"。
        匹配策略（三级降级）：
        1. 精确子串匹配：claim_text 是 entry.argument 的子串
        2. 关键词交集匹配：至少 2 个关键词重叠
        3. 降级到最近一个未被挑战的论证（最后手段）
        """
        # 提取论点部分（去掉 "发言者名: " 前缀）
        claim_text = target_claim.split(": ", 1)[-1] if ": " in target_claim else target_claim

        # 策略1：精确子串匹配
        for entry in reversed(self.arguments):
            if not entry.was_challenged and claim_text in entry.argument:
                entry.was_challenged = True
                entry.challenger = challenger
                entry.challenge_round = round_num
                return

        # 策略2：关键词交集匹配
        claim_words = set(claim_text.replace("，", " ").replace("。", " ").replace("、", " ").split())
        best_match = None
        best_overlap = 0
        for entry in reversed(self.arguments):
            if entry.was_challenged:
                continue
            arg_words = set(entry.argument.replace("，", " ").replace("。", " ").replace("、", " ").split())
            overlap = len(claim_words & arg_words)
            if overlap > best_overlap:
                best_overlap = overlap
                best_match = entry
        if best_match and best_overlap >= 2:
            best_match.was_challenged = True
            best_match.challenger = challenger
            best_match.challenge_round = round_num
            return

        # 策略3：降级到最近一个未被挑战的论证
        for entry in reversed(self.arguments):
            if not entry.was_challenged:
                entry.was_challenged = True
                entry.challenger = challenger
                entry.challenge_round = round_num
                return

    def get_unresolved_challenges(self, limit: int = 2) -> list[ArgumentEntry]:
        """获取未回应的挑战。"""
        unresolved = [
            e for e in self.arguments
            if e.was_challenged and not e.challenge_resolved
        ]
        return unresolved[-limit:]

    def to_prompt_text(self, limit: int = 2) -> str:
        """生成注入 prompt 的挑战文本。"""
        challenges = self.get_unresolved_challenges(limit)
        if not challenges:
            return ""
        parts = ["【未回应的质疑】"]
        for c in challenges:
            parts.append(f"- {c.challenger}在第{c.challenge_round}轮质疑了你的论点：{c.argument}")
        return "\n".join(parts)
```

#### SpeechOutput 新增字段

```python
from pydantic import model_validator

class SpeechOutput(BaseModel):
    # ... 现有字段 ...

    # 立场自声明（新增，Thesis/Dissent/Concede 时必填）
    stance_update: str | None = Field(
        default=None,
        description="你在当前问题上的立场，一句话。如果你之前表达过立场但现在修正了，也请说明。"
        "当 speech_type 为 Thesis/Dissent/Concede 时必须填写。"
    )
    stance_confidence: str = Field(
        default="tentative",
        description="你对这个立场的确信程度",
        json_schema_extra={"enum": ["strong", "tentative", "conflicted"]},
    )

    # 反驳目标声明（新增，Dissent 时必填）
    target_claim: str | None = Field(
        default=None,
        description="你反驳的具体论点是什么，一句话概括。仅在 Dissent 类型时填写。"
        "格式：'发言者名: 论点概括'。"
    )

    @model_validator(mode="after")
    def validate_conditional_required(self) -> "SpeechOutput":
        """条件必填验证：Thesis/Dissent/Concede 时 stance_update 必须填写。

        采用 warning + 自动填充策略（而非 raise ValueError），原因：
        - LLM 输出不符合 schema 的情况经常发生，raise 会触发 _extract_speech_from_error fallback
        - fallback 会丢失原始 speech_type，退化为 Extend，导致立场追踪系统产生缺失数据
        - 自动填充默认值（"（未明确表达）"）比完全丢失更好
        """
        if self.speech_type in ("Thesis", "Dissent", "Concede") and not self.stance_update:
            logger.warning(f"speech_type={self.speech_type} 但 stance_update 为空，自动填充")
            object.__setattr__(self, "stance_update", "（未明确表达）")
        if self.speech_type == "Dissent" and not self.target_claim:
            logger.warning(f"speech_type=Dissent 但 target_claim 为空，自动填充")
            object.__setattr__(self, "target_claim", "（未指明具体论点）")
        return self
```

### 6.3 白板：双层结构

#### 白板板块精简

| 当前板块 | 变化 | 理由 |
|---------|------|------|
| `current_focus` | 保留，由战略家直接写入 | 替代主持人的 pending_question |
| `discussion_phase` | 保留 | 不变 |
| `current_topic` | 合并到 current_focus | 冗余 |
| `consensus` | 拆分为节点级+全局级 | 避免稀释效应 |
| `disagreements` | 拆分为节点级+全局级 | 避免稀释效应 |
| `backlog` | 合并到议程图 | 不再需要独立板块 |
| `surprises` | 保留，增加 node_id 标注 | 不变 |
| `agenda_trace` | 被议程图替代 | 冗余 |
| `active_concepts` | 保留 | 不变 |
| `search_materials` | 保留 | 不变 |
| `concept_load` | 保留 | 不变 |
| `dimension_map` | 被议程图替代 | 冗余 |

**净效果**：12 个板块 → 8 个板块 + 议程图节点内嵌的结构化数据。

#### 节点级白板条目

```python
# src/memory/whiteboard.py 中修改

@dataclass
class WhiteboardEntry:
    content: str
    section: str
    round_added: int = 0
    added_by: str = ""
    cold: bool = False
    metadata: dict = field(default_factory=dict)
    node_id: str | None = None  # 新增：关联的议程图节点
```

**写入规则**：
- 记录员在 `sync_whiteboard` 时，对共识/分歧条目标注 `node_id`
- 查询时按 `node_id` 过滤，获取某个问题节点的所有共识/分歧
- `node_id` 为 `None` 的条目是全局级（跨节点的结构性共识/分歧）

### 6.4 记忆注入的 token 预算

```python
# src/core/context_manager.py 中新增

def _build_memory_injection(
    self,
    agent,
    current_node_id: str,
    agenda_graph,
    whiteboard,
) -> str:
    """为当前发言构建记忆注入，总量控制在 400 字以内。"""
    parts = []

    # 1. 立场图谱：只注入当前问题 + 直接依赖问题的立场
    relevant_nodes = [current_node_id] + agenda_graph.get_dependencies(current_node_id)
    stance_text = agent.memory.position_map.to_prompt_text(relevant_nodes)
    if stance_text:
        parts.append(stance_text)

    # 2. 论证库存：只注入未回应的挑战（最多 2 条）
    challenge_text = agent.memory.argument_inventory.to_prompt_text(limit=2)
    if challenge_text:
        parts.append(challenge_text)

    # 3. 节点级共识/分歧：只注入当前节点的
    node_entries = whiteboard.get_by_node(
        current_node_id,
        sections=["consensus", "disagreements"],
    )
    if node_entries:
        parts.append("【当前问题上的共识与分歧】")
        for entry in node_entries:
            parts.append(f"- [{entry.section}] {entry.content}")

    return truncate_to_tokens("\n\n".join(parts), max_tokens=400)
```

**Token 来源**：从当前 whiteboard 预算（1500 tokens）中拆分：
- 全局白板：800 tokens（精简后的 8 个板块）
- 角色记忆注入：400 tokens（立场 + 挑战 + 节点上下文）
- 净省 300 tokens（因为去除了与当前问题无关的全局共识/分歧）

---

## 七、主持人和记录员的调整

### 7.1 主持人：转向场域感知

当前主持人的职责被战略家分担后，主持人的核心价值转向**场域感知**：

- **不再决定**：讨论什么（战略家决定）、阶段是什么（代码状态机决定）
- **仍然决定**：谁来说（基于 intent + 能量 + 互动模式）、怎么说（场域提示）
- **新增职责**：感知参与者的情绪和能量状态，输出 `emotional_temperature` 和 `perceived_tension`

`AgendaDecision` 的变化：
- 移除 `phase` 字段（由 PhaseState 控制）
- 移除 `pending_question`（由战略家的 `current_question` 替代）
- 保留 `speakers`、`notice`、`reject_intents`、`emotional_temperature`、`perceived_tension`

### 7.2 记录员：新增立场校验

记录员在 `RoundAnalysis` 中新增：

```python
class RoundAnalysis(BaseModel):
    # ... 现有字段 ...

    # 新增：立场一致性校验
    stance_inconsistencies: list[StanceFlag] = Field(
        default_factory=list,
        description="检测到的立场不一致：角色声明的立场与实际论证的偏差"
    )

    # 新增：问题归属标注
    speech_episode_mapping: dict[str, tuple[str, list[str]]] = Field(
        default_factory=dict,
        description="发言 ID -> (主归属问题, [交叉引用问题])"
    )

@dataclass
class StanceFlag:
    agent_id: str
    question_id: str
    declared_stance: str     # 角色自声明的立场
    actual_argument: str     # 角色实际的论证
    inconsistency: str       # 不一致的描述
```

---

## 八、实施计划

### 8.0 前置：测试基线（在任何改动前完成）

项目当前没有 `tests/` 目录。对于架构级变更，需要先建立核心组件的测试基线作为安全网。

| 测试目标 | 覆盖范围 | 工作量 |
|---------|---------|--------|
| `DimensionState.check_switch_needed()` | 4 条切换规则的边界条件 | 小 |
| `PhaseState.update()` | 合法转移图 + closing_window | 小 |
| `ArgumentStack.update_from_round()` | 支点累积、挑战追踪、条目上限 | 小 |
| `Whiteboard.to_prompt_text()` / `to_brief_prompt_text()` | 冷存储过滤、双视图输出 | 小 |
| `ContextManager.build_context()` | token 预算截断、区段分配 | 中 |
| `salon.py execute_round()` 集成测试 | 端到端一轮讨论的完整流程 | 中 |

**目标**：在阶段一启动前，至少覆盖前 4 个组件的单元测试。集成测试可以在阶段一完成后补充。

### 8.1 阶段一：基础改进（低风险，高收益，无架构依赖）

| 变更 | 工作量 | 影响文件 | 说明 |
|------|--------|---------|------|
| 新增 Thesis/Concede 发言类型 | 小 | `base.py`, `prompts.py` | 改枚举 + 调整 prompt 中的类型说明 |
| SpeechOutput 增加 stance_update/stance_confidence/target_claim | 小 | `base.py` | 三个字段 + Pydantic validator |
| ArgumentStack 增加 PositionMap | 中 | `agent_memory.py` | 新增类，不修改现有逻辑 |
| ArgumentStack 增加 ArgumentInventory（基础版） | 中 | `agent_memory.py` | 基于 mentions+Dissent+target_claim 的挑战检测 |
| 白板板块精简（12→8） | 中 | `whiteboard.py`, `scribe.py` | 合并/删除冗余板块 |

**验证方式**：跑 2-3 个话题，对比 speech_type 分布的熵值（应增加）、立场追踪的准确性。

### 8.2 阶段二：Soul 分层加载（中风险，高收益）

| 变更 | 工作量 | 影响文件 | 说明 |
|------|--------|---------|------|
| Soul 文件拆分为目录结构 | **大（写作工作）** | 所有 `config/souls/*.md` | 每个 Soul 拆为 core + strategies + modifiers |
| SoulLoader 支持分层加载 | 中 | `soul.py` | 新增 `_load_layered()` 方法 |
| Soul.build_prompt() 支持按需拼接 | 中 | `soul.py` | 根据 speech_type + scene_context 选择模块 |
| generate_intent() 输出 scene_context | 小 | `base.py`, `prompts.py` | 在 HandSignal 中增加字段 |
| 精简 DISCUSSION_BEHAVIOR_RULES | 小 | `prompts.py` | 从 9 条精简到 5-6 条核心规则 |

**Soul 拆分工作量细化**：
- 4 个核心角色（惠子、卡尔、达文、苏拉奥迪）× (1 core + 6 strategies + 6 modifiers) = **52 个文件**
- 每个策略模块需要从原始 Soul 中提炼，保证独立可读、互不冲突
- 估算：3-5 人天的**写作工作**（非代码工作）
- 建议分批迁移：先迁移 1 个角色（如惠子），验证效果后再迁移其余 3 个

**验证方式**：A/B 对比同一话题下新旧架构的发言多样性、角色一致性。

### 8.3 阶段三：议程图 + 策略输出重构 + 记忆重构（中高风险，架构级变更）

> **注意**：原阶段二中的"移除 cot_template，改为 thinking_hints"已移至本阶段，因为它依赖 `StrategyOutputV2`（本阶段的核心变更）。

| 变更 | 工作量 | 影响文件 | 说明 |
|------|--------|---------|------|
| AgendaGraph 数据结构 | 中 | 新文件 `agenda_graph.py` | 纯数据结构 + 状态查询，不持有配置 |
| 战略家输出 Schema V2 | 大 | `strategist.py`, `salon.py` | 移除 cot_template，新增 current_question + discussion_intent + thinking_hints + agenda_updates |
| SessionController 接入 AgendaGraph | 大 | `session_controller.py`, `salon.py` | 替代 DimensionState，持有 check_switch_needed() 逻辑 |
| QuestionEpisode + EpisodeTracker | 中 | `stream.py` | 双层对话流 |
| 白板 node_id 标注 | 中 | `whiteboard.py`, `scribe.py` | 节点级共识/分歧 |
| 记录员 stance_inconsistencies | 中 | `scribe.py` | 立场校验 |
| ContextManager 记忆注入重构 | 大 | `context_manager.py` | 相关性过滤 + token 预算重分配 |

**验证方式**：
- 议程图推进：3 个话题 × 10 轮，检查节点状态转换是否正确
- 维度切换：检查 `check_switch_needed()` 的触发是否符合预期
- 白板信息：检查 node_id 标注是否正确关联
- 完整会话：端到端运行，检查讨论质量和节奏

### 8.4 阶段四（可选）：深度 Agent 化

| 变更 | 工作量 | 说明 |
|------|--------|------|
| 主持人 Agent 化（自主感知+决策） | 大 | 当前主持人已足够好用，优先级低 |
| 记录员 Agent 化（自主识别讨论模式） | 大 | 同上 |
| 议程图动态更新（战略家增删问题节点） | 中 | 依赖阶段三的 AgendaGraph |

---

## 九、风险与缓解

### 9.1 高风险项

| # | 风险 | 概率 | 影响 | 缓解措施 | 状态 |
|---|------|------|------|---------|------|
| 1 | Soul 分层后认知一致性断裂 | **高** | 高 | 三段文本拼接后 LLM 不按层级优先级处理；策略模块之间可能矛盾。**缓解**：先拆 1 个角色做 A/B 测试，检查同一发言中是否存在自我矛盾指令；策略模块写作时避免与核心身份矛盾 | 需阶段二验证 |
| 2 | 议程图动态节点爆炸 | 中 | 高 | 战略家每轮 add 新节点导致图膨胀。**缓解**：`MAX_DYNAMIC_NODES=5` 限制；park/merge 违反约束时静默忽略 + 日志警告，不触发重试 | 已修复 |
| 3 | 立场追踪 LLM 输出不可靠 | 中 | **高** | stance_update validator 从 `raise ValueError` 改为 `logger.warning` + 自动填充默认值（"（未明确表达）"）。避免触发 fallback 丢失原始 speech_type | 已修复 |
| 4 | `mark_challenged()` 匹配精度低 | 中 | **高** | 三级降级策略：精确子串 → 关键词交集（≥2 词重叠）→ 最近未挑战论证。避免错误的挑战归属导致 prompt 注入误导 | 已修复 |
| 5 | 无自动化测试基线 | 高 | 高 | 阶段一前补充核心组件单元测试（DimensionState、PhaseState、ArgumentStack、Whiteboard） | 已补充 |

### 9.2 中风险项

| # | 风险 | 概率 | 影响 | 缓解措施 | 状态 |
|---|------|------|------|---------|------|
| 6 | 议程图双重控制的时序问题 | 中 | 中 | SessionController.check_switch_needed() 在轮次开始时运行，战略家 agenda_updates 在轮次中间返回。违反约束时静默忽略，不触发重试 | 已补充 |
| 7 | merge 操作的审批语义模糊 | 中 | 中 | 不允许合并到 ACTIVE 状态的节点（简单规则，不需要 LLM 审批） | 已补充 |
| 8 | ADAPTIVE 策略选错节点 | 中 | 中 | 优先无依赖的节点（更基础），然后按 exploration_order：`min(ready, key=lambda n: (len(n.dependencies), n.exploration_order))` | 已修复 |
| 9 | `_should_load_modifier()` 关键词匹配脆弱 | 中 | 中 | 改为基于 discussion_intent 的规则映射 + scene_context | 已修复 |
| 10 | Soul 拆分工作量被低估 | 中 | 中 | 细化为 3-5 人天写作工作，分批迁移 | 已补充 |
| 11 | 阶段二/三隐性耦合 | 中 | 中 | 拆分阶段 2a（Soul）+ 2b（策略变更归入阶段三） | 已修复 |
| 12 | EpisodeTracker 摘要触发无兜底 | 中 | 中 | 问题集长期不结束时上下文窗口溢出。**缓解**：实施时加 `max_episode_rounds` 配置项，超限时强制触发摘要 | 需阶段三实施 |
| 13 | 白板精简后议程感知丢失 | 中 | 中 | agenda_trace 的"首尾保留"逻辑在新架构中是否有等价物。**缓解**：议程图状态通过白板 dimension_map 替代物注入 prompt | 需阶段三验证 |

### 9.3 低风险项

| # | 风险 | 概率 | 影响 | 缓解措施 | 状态 |
|---|------|------|------|---------|------|
| 14 | 新旧格式 Soul 并存导致维护负担 | 低 | 中 | 保留向后兼容，渐进迁移 | 已识别 |
| 15 | 记忆注入的 token 预算不够用 | 低 | 中 | 400 字限制可调；相关性过滤可优化 | 已识别 |
| 16 | 非核心角色全量加载导致注意力分配不均 | 低 | 低 | debater/annie 等角色退化为全量加载，与核心角色 prompt 体积差异大。**缓解**：这些角色主要用于 debate 模式，不影响 salon 模式核心目标 | 已识别 |
| 17 | `_build_strategy_injection_v2` 硬编码角色名 | 低 | 低 | 设计文档示例代码，实施时从配置读取角色名列表 | 已识别 |

---

## 十、与现有文档的关系

| 文档 | 关系 |
|------|------|
| `docs/refactor-plan.md` | Phase 1-4 已完成，是本文档的前置基础 |
| `docs/strategist-upgrade.md` | Phase 5（反滥调机制）可与本文档的阶段一并行实施 |
| `docs/specification.md` | 本文档是对沙龙模式的架构升级，不影响其他模式 |

---

## 附录 A：配置变更

### config/default.yaml 新增项

```yaml
# 议程图配置（替代 dimension 相关配置）
agenda:
  max_rounds_per_node: 4          # 每个问题节点最多讨论轮数
  exploration_strategy: adaptive   # breadth / depth / adaptive
  allow_dynamic_nodes: true        # 是否允许讨论中添加新问题节点

# Soul 加载配置
soul:
  layered_loading: true            # 是否启用分层加载
  strategy_token_budget: 400       # Layer 1 策略的最大 token 数
  modifier_token_budget: 200       # Layer 2 修饰的最大 token 数

# 记忆注入配置
memory:
  stance_injection: true           # 是否注入立场图谱
  challenge_injection: true        # 是否注入未回应挑战
  node_context_injection: true     # 是否注入节点级上下文
  max_injection_tokens: 400        # 记忆注入的总 token 上限
```
