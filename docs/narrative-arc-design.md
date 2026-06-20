# 分形叙事弧线设计（v2 — 整合全部讨论共识）

> 状态：待实现 | 关联会话：s_cbd12fe2 | 日期：2026-06-19
> 修订：v2 整合三轮方案迭代的全部共识（分离时钟、语义相变、非对称分发、单一事实来源）

---

## 一、问题描述

当前系统将讨论视为"信息处理"而非"叙事体验"。参与者从第1轮就进入深度分析，没有"立论→交锋→收束"的渐进感。对观众来说，缺少开始、渐进、高潮、结尾的节奏。

### 1.1 具体表现

1. **开局即深度**：战略家的第一个问题就是"凭什么断言现代人类在基因上仍是更新世产物？进化错配的实证边界在哪里？"——参与者没有机会先建立立场，直接被迫进入专业分析
2. **缺乏渐入感**：参与者没有"先用个人经历或直觉切入"的阶段，全程都是理论层面的交锋
3. **无收束感**：讨论在到达最大轮次时戛然而止，没有"各方最终立场陈述"的终章

### 1.2 为什么不能用全局百分比映射阶段

| 方案 | 致命问题 |
|------|---------|
| 全局进度(0-100%)映射阶段 | 新维度在60%处切入时被强制进入"交锋"模式，参与者对该维度还没有立场 |
| 百分比硬切阶段 | 第2轮的自然冲突被"你还在开局阶段"拉回；第75%白热化争论被"进入收束"强制平息 |
| 开放式开局问题 | LLM 的对齐倾向导致安全、同质化的回答，尖锐问题反而是"防守策略" |
| 进度映射 discussion_intent | 架空战略家的动态判断能力，退化为规则树 |
| prompt 随阶段硬切 | 参与者 Memory 中充满上一轮的进攻意图，突然被告知"寻找共识"导致上下文撕裂 |

**核心矛盾**：系统是多维度的（每个维度有自己的生命周期），但叙事弧线如果绑定全局进度，就会和维度切换产生冲突。

---

## 二、设计总览

### 2.1 核心原则

1. **每个维度有自己的叙事弧线**，不绑定全局进度
2. **弧线绑定 Stage（维度），不绑定 Node（问题节点）**——维度内切换节点不重置弧线
3. **阈值动态化**——弧线各阶段的轮次占比可配置，运行时按 `max_rounds_per_dim` 计算
4. **分离时钟**——时间信号（`dim_round_count`）只喂给战略家，参与者听从战略家的 `discussion_intent`
5. **语义相变**——不新增姿态层，而是让已有的 `speech_type` 在不同阶段获得不同语义
6. **非对称分发**——每个参与者收到的建议动作因其 Soul 而异，天然避免大合唱
7. **单一事实来源**——`AgendaGraph` 是唯一的 Stage 事实来源，`DimensionState` 通过变化检测被动更新

### 2.2 维度内弧线结构

```
破题 (占比 ~30%)    用直觉/经历划定阵营，不要求学术论证
    ↓
展开/交锋 (占比 ~45%)  针对具体分歧正面碰撞，拳拳到肉
    ↓
收束 (占比 ~25%)    明确残留分歧，各方最终立场陈述
```

**轮次分配由战略家决定**，不由代码硬编码。但战略家接收系统时钟（`phase_hint`）作为软约束，确保弧线整体推进。

---

## 三、分离时钟架构（Split-Clock Architecture）

### 3.1 为什么需要分离

存在一个隐蔽的循环依赖：
- 参与者的语义相变应该由 `discussion_intent` 驱动（而非代码硬判断）
- 但 `discussion_intent` 是战略家自由生成的
- 如果不给战略家时间感知，它可能在第 1 轮输出 `deepen`（跳过破题），或在第 10 轮仍输出 `explore`（卡在破题）

**解法**：保留两套逻辑，明确主从关系。

### 3.2 信号流

```
dim_round_count + 动态阈值
        │
        ▼
   phase_hint（时间信号，软约束）
        │
        ▼
┌─────────────────────────────┐
│    战略家 (LLM)              │ ← 收到 phase_hint + 偏离警告
│  输出 discussion_intent      │    有自主权推翻弧线建议
└─────────────────────────────┘
        │
        ▼
   INTENT_TO_PHASE 硬映射
        │
        ▼
   _build_phase_reflection(intent_phase, soul_postures)
        │
        ▼
┌─────────────────────────────┐
│   参与者 (LLM)               │ ← 收到：情景广播 + 语义重定义后的 speech_type + 非对称建议
│  输出 speech + speech_type   │    只听 discussion_intent 一个信号
└─────────────────────────────┘
```

### 3.3 两层信号的职责划分

| 信号 | 来源 | 作用对象 | 性质 | 说明 |
|------|------|---------|------|------|
| `phase_hint`（时间信号） | `dim_round_count` + 动态阈值 | 战略家 | **软约束** | "我建议你在这个阶段输出这个 intent" |
| `discussion_intent`（意图信号） | 战略家的 LLM 判断 | 参与者 | **硬执行** | "你的 speech_type 在这个阶段意味着什么" |

**关键约束**：参与者**永远不直接读取 `dim_round_count`**。战略家是唯一的指挥者，`dim_round_count` 只是战略家的参谋。

### 3.4 战略家推翻弧线的权力

如果讨论在第 5 轮自然退回到需要探索的状态，战略家可以输出 `explore`，参与者退回破题姿态。**这是特性，不是 bug**——战略家的语义判断优先于代码的机械时钟。

但无约束的推翻会导致混乱，因此需要偏离计数器（见第五章）。

---

## 四、弧线时间时钟（Arc Time Clock）

### 4.1 弧线绑定 Stage，不绑定 Node

在 V2 的 AgendaGraph 架构中，一个 Stage（维度）可以包含多个 Node（问题节点）。叙事弧线的生命周期属于 **Stage**，不属于 **Node**。

**原因**：如果绑定 Node，战略家在维度内切换 Node（`add` → `advance`）会导致 `rounds_discussed` 归零，触发"破题"重置——在交锋高潮时强行踩刹车，造成上下文撕裂。

**具体行为**：
- 同一 Stage 内切换 Node：`dim_round_count` 持续累加，弧线不重置
- 跨 Stage 切换：`dim_round_count` 归零，弧线重置为"破题"

### 4.2 动态阈值（非硬编码）

阈值不能是写死的整数（如 2、5），必须是基于 `max_rounds_per_dim` 的动态比例值。否则在短维度（如 10 轮 / 3 维度 ≈ 3.3 轮/维度）下，弧线永远走不到"交锋"就被强制切走。

```python
def compute_arc_thresholds(max_dim_rounds: int) -> tuple[int, int]:
    """根据维度最大轮次计算弧线阶段阈值。

    Returns:
        (opening_threshold, contention_threshold)
        - dim_round_count < opening_threshold → 破题
        - opening_threshold <= dim_round_count < contention_threshold → 展开/交锋
        - dim_round_count >= contention_threshold → 深化/收束
    """
    opening = max(1, round(max_dim_rounds * 0.3))
    contention = max(opening + 1, round(max_dim_rounds * 0.75))
    return opening, contention
```

**示例**：

| `max_rounds_per_dim` | opening | contention | 破题 | 交锋 | 收束 |
|:---:|:---:|:---:|:---:|:---:|:---:|
| 3 | 1 | 2 | 1轮 | 1轮 | 1轮 |
| 4 | 1 | 3 | 1轮 | 2轮 | 1轮 |
| 6 | 2 | 5 | 2轮 | 3轮 | 1轮 |
| 8 | 2 | 6 | 2轮 | 4轮 | 2轮 |
| 10 | 3 | 8 | 3轮 | 5轮 | 2轮 |

### 4.3 配置方式

```yaml
# config/default.yaml
narrative_arc:
  opening_ratio: 0.30        # 破题阶段占比
  contention_ratio: 0.75     # 展开/交锋截止占比
  # 收束阶段 = 1.0 - contention_ratio = 0.25
  # 阈值在运行时由 compute_arc_thresholds() 计算
```

---

## 五、战略家层：时间感知与偏离控制

### 5.1 phase_hint 生成

战略家每轮收到 `phase_hint`，告知当前弧线阶段。这是**软约束**，不是硬命令。

```python
dim_rounds = session_ctrl.dimension.dim_round_count
max_dim_rounds = config.discussion.max_rounds_per_dimension
opening_t, contention_t = compute_arc_thresholds(max_dim_rounds)

if dim_rounds < opening_t:
    phase_hint = (
        "破题阶段。参与者还没有建立立场。"
        "你的 current_question 应该指向一个具体的、有争议空间的问题。"
        "建议 discussion_intent 为 establish 或 explore。"
    )
elif dim_rounds < contention_t:
    phase_hint = (
        "展开/交锋阶段。参与者已亮明立场，核心矛盾已暴露。"
        "针对具体分歧制造碰撞，追问立场之间的矛盾。"
        "建议 discussion_intent 为 contend 或 deepen。"
    )
else:
    phase_hint = (
        "深化/收束阶段。如果多轮交锋后无新观点，"
        "考虑通过 agenda_updates 推进到新维度。"
        "建议 discussion_intent 为 synthesize。"
    )
```

### 5.2 偏离计数器

如果战略家的 `discussion_intent` 持续偏离弧线建议，注入警告（不强制覆盖）：

```python
class ArcDeviationTracker:
    """追踪战略家对叙事弧线建议的偏离。"""

    def __init__(self):
        self.deviation_count: int = 0
        self.last_deviation_reason: str = ""

    def check(
        self,
        strategy_intent: str,
        arc_recommended_intent: str,
    ) -> None:
        if strategy_intent != arc_recommended_intent:
            self.deviation_count += 1
        else:
            self.deviation_count = 0

    def get_warning(self) -> str:
        if self.deviation_count >= 2:
            return (
                f"\n⚠️ 你已经连续 {self.deviation_count} 轮偏离叙事弧线建议。"
                f"如果这是有意的，请在 moderator_notice 中说明原因。"
                f"如果不是，请调整 discussion_intent。"
            )
        return ""
```

**设计原则**：审计而非干预——不强制覆盖，但让偏离可见。战略家有充分理由时可以继续偏离并解释原因。

### 5.3 弧线阶段信息注入

战略家在做 `agenda_updates` 决策时，应看到当前弧线阶段：

```python
# 注入到战略家 prompt
f"""=== 叙事弧线 ===
当前维度已讨论 {dim_rounds} 轮（共 {max_dim_rounds} 轮上限），处于【{arc_phase}】阶段。
- 破题阶段（<{opening_t}轮）：适合建立立场，不宜切换
- 展开/交锋阶段（{opening_t}-{contention_t-1}轮）：核心碰撞期，除非讨论明显停滞，不宜切换
- 深化/收束阶段（>={contention_t}轮）：可以考虑推进到新维度"""
```

---

## 六、参与者层：语义相变与非对称分发

### 6.1 核心机制：劫持 speech_type 的语义

不新增姿态层，而是让已有的 `speech_type`（Thesis/Dissent/Extend/Concede/Ask/New_Angle/Pass）在不同阶段获得不同的语义含义。参与者不需要学习新的动作空间——它只需要知道"在这个阶段，你已有的动作意味着什么"。

**与纯姿态库方案的区别**：
- 纯姿态库：新增一层姿态选项 → 与 `speech_type` 语义冲突、Token 膨胀、选择疲劳
- 语义相变：重定义已有 `speech_type` 的阶段含义 → 零冲突、低 Token、无额外选择层

### 6.2 phase_reflection 构建流程

参与者的 `_build_phase_reflection()` 不再直接读取 `dim_round_count`，而是听从战略家的 `discussion_intent`：

```python
# 硬映射：discussion_intent → 弧线阶段
INTENT_TO_PHASE = {
    "establish": "opening",
    "explore": "opening",
    "contend": "contention",
    "deepen": "contention",
    "synthesize": "closing",
}

def _build_phase_reflection(
    discussion_intent: str,
    is_first_speaker_in_dim: bool,
    soul_postures: dict[str, list[str]],
    round_info: str,
) -> str:
    """根据战略家的 intent 和角色 Soul 构建阶段感知 prompt。"""

    phase = INTENT_TO_PHASE.get(discussion_intent, "contention")

    # 从 Soul 元数据获取该角色在当前阶段的建议动作
    suggested = soul_postures.get(phase, [])
    suggestion_text = ""
    if suggested:
        suggestion_text = f"\n建议动作：{' / '.join(suggested)}。"

    if phase == "opening":
        if is_first_speaker_in_dim:
            return (
                f"【当前情景】：新议题刚抛出，画布空白，尚未有人表态。"
                f"请不要进行学术论证。"
                f"\n【合法动作的特殊含义】："
                f"\n- Thesis：用你的第一直觉或生活经验划定阵营，给出靶子。"
                f"\n- Dissent：质疑这个问题本身的有效性或隐藏的偏见。"
                f"\n- Ask：用一个反常识的问题试探其他人的底线。"
                f"\n- Pass：你确实没有想说的。"
                f"{suggestion_text}"
            )
        else:
            return (
                f"【当前情景】：破冰者已亮明立场，各方阵营尚未成型。"
                f"\n【合法动作的特殊含义】："
                f"\n- Thesis：用你的视角划定自己的阵营（不是附和前者）。"
                f"\n- Dissent：用一句话指出你与前者直觉上的根本冲突。"
                f"\n- Extend：用另一个意想不到的角度为前者补充弹药（不是重复他的话）。"
                f"\n- Ask：用反问试探，暂不暴露底牌。"
                f"{suggestion_text}"
            )

    elif phase == "contention":
        return (
            f"【当前情景】：讨论已进入交锋期，阵营清晰，核心矛盾已暴露。不需要再铺垫。"
            f"\n【合法动作的特殊含义】："
            f"\n- Dissent：精准攻击对方推论中的致命漏洞（如代价、极端场景、逻辑断裂）。"
            f"\n- Extend：在他人论点上推进新一步，或综合多方观点。"
            f"\n- Concede：承认对方论点的合理性，但划定你的底线。"
            f"\n- New_Angle：引入尚未被考虑的视角（慎用——不要逃避交锋）。"
            f"{suggestion_text}"
        )

    else:  # closing
        return (
            f"【当前情景】：本维度时间即将耗尽。不要再开启新的战场或纠缠于细枝末节。"
            f"\n【合法动作的特殊含义】："
            f"\n- Thesis：给出一锤定音的结论，概括你的最终立场。"
            f"\n- Concede：坦白承认你与某人存在永远无法弥合的分歧，并说明为什么这种分歧是有价值的。"
            f"\n- Extend：寻找刚才激烈交锋中大家不自觉达成一致的底层逻辑。"
            f"{suggestion_text}"
        )
```

### 6.3 非对称分发：千人千面

**核心洞察**：不要把所有选项给所有人。每个参与者只收到 1-2 个最符合其性格的建议动作。

**实现方式**：在 Soul 的 `core.md` 中声明默认姿态（一次性写作成本，零运行时 LLM 成本）：

```yaml
# config/souls/nietzsche/core.md 的 frontmatter
default_postures:
  opening: ["Dissent: 嘲讽问题的平庸前提", "Thesis: 抛出极端直觉"]
  contention: ["Dissent: 精准攻击逻辑漏洞", "Extend: 从新角度推进"]
  closing: ["Thesis: 一锤定音", "Concede: 承认无法弥合的分歧"]
```

```yaml
# config/souls/wang_yangming/core.md 的 frontmatter
default_postures:
  opening: ["Thesis: 从心学角度直指核心"]
  contention: ["Extend: 在他人论点上推进", "Concede: 承认合理性但划定边界"]
  closing: ["Thesis: 概括最终立场", "Extend: 提取共识"]
```

**效果**：
- 每个角色只多收到 20-30 个 tokens（极低成本）
- 选项是为其量身定制的 1-2 个，LLM 的"安全偏好"无从发作
- 大合唱在 prompt 下发的那一刻就被非对称的信息差彻底粉碎

### 6.4 破冰者检测

不依赖 LLM 从内存流推断（误判风险高），而是显式标注在情景广播中：

```python
# 在 _build_phase_reflection 调用时传入
is_first_speaker_in_dim = (dim_round_count == 0 and current_speaker_index == 0)

# 或者更精确：检查当前维度内是否已有发言
is_first_speaker_in_dim = not ctx.memory.stream.has_speeches_in_current_stage()
```

情景广播中显式标注：
```
你是本维度的第一位发言者。
```

---

## 七、状态管理：单一事实来源

### 7.1 双重事实来源的根本问题

系统中存在两个独立的事实来源：
- **事实 A**：`AgendaGraph` 认为当前 Stage 是什么（通过 `current_node.parent_stage`）
- **事实 B**：`DimensionState` 认为当前 Dimension 是什么（通过 `current_dimension_id`）

每次 `agenda_updates` 操作（`add`+`advance`、`park`、`merge`）都必须小心翼翼地两边手动同步，否则状态撕裂。

### 7.2 修复：单一事实来源 + Stage 变化检测

V2 模式下，`AgendaGraph` 是唯一的事实来源。`DimensionState` 的游标通过检测 `AgendaGraph` 的 Stage 变化来被动更新：

```python
class SessionController:
    def __init__(self):
        # ... 现有字段 ...
        self._last_seen_stage_id: str | None = None

    def advance_round(self, round_num: int) -> None:
        """每轮开始时调用。"""
        if self.agenda_graph:
            current_node = self.agenda_graph.get_current_node()
            if current_node:
                current_stage_id = current_node.parent_stage or current_node.id

                if current_stage_id != self._last_seen_stage_id:
                    # Stage 变化了——不管变化原因是什么，弧线重置
                    old_stage_id = self._last_seen_stage_id
                    self._last_seen_stage_id = current_stage_id
                    self.dimension.dim_round_count = 0
                    self.dimension.dim_start_round = round_num
                    logger.info(
                        f"[ArcReset] Stage 变更: {old_stage_id} -> {current_stage_id}, "
                        f"dim_round_count 重置为 0"
                    )
                else:
                    # 同一个 Stage，正常累加
                    self.dimension.dim_round_count = (
                        round_num - self.dimension.dim_start_round
                    )

        # ... 后续逻辑 ...
```

### 7.3 这个模式消灭的同步问题

| 场景 | 旧模式（手动同步） | 新模式（变化检测） |
|------|-------------------|-------------------|
| `add`+`advance` 跨 Stage | ❌ 每个分支手动调 `switch_to_next()` | ✅ `current_stage_id` 变了，自动重置 |
| `park` 导致跳到其他 Stage | ❌ 需要额外检查 | ✅ `current_stage_id` 变了，自动重置 |
| 代码强制切换 | ✅ 已有 `switch_to_next()` | ✅ 统一路径 |
| `merge` 导致 Node 归属变化 | ❌ 容易遗漏 | ✅ `current_stage_id` 变了，自动重置 |
| 未来新增的任何切换操作 | ❌ 每个新操作都需记得同步 | ✅ 只要 `current_node` 变了，自动检测 |

**关键优势**：代码只认**客观结果**——不管战略家用什么操作，只要 `parent_stage` 变了，弧线立刻重置。不依赖"每条路径都记得调用同步函数"。

---

## 八、完整数据流示例

### 8.1 场景：维度 A 的第 1 轮（破题）

```
1. SessionController.advance_round(1)
   - current_stage_id = "stage_a"，last_seen = None → Stage 变更
   - dim_round_count = 0

2. compute_arc_thresholds(6) → opening_t=2, contention_t=5

3. phase_hint = "破题阶段。建议 discussion_intent 为 establish 或 explore。"

4. 战略家输出：
   - discussion_intent = "establish"
   - current_question = "你认为自由意志是一种幻觉吗？为什么？"

5. INTENT_TO_PHASE["establish"] → "opening"

6. dim_round_count == 0 且是第一个发言者 → is_first_speaker_in_dim = True

7. 参与者 A（马克思）收到：
   【当前情景】：新议题刚抛出，画布空白，尚未有人表态。
   【合法动作的特殊含义】：
   - Thesis：用你的第一直觉或生活经验划定阵营，给出靶子。
   - Dissent：质疑这个问题本身的有效性或隐藏的偏见。
   建议动作：Dissent: 从唯物主义角度质疑问题的预设 / Thesis: 抛出你的核心立场。

8. 马克思选择 Dissent，输出："这个问题本身就是唯心主义的伪命题……"
```

### 8.2 场景：维度 A 的第 4 轮（交锋）

```
1. SessionController.advance_round(4)
   - current_stage_id = "stage_a"，last_seen = "stage_a" → 同一 Stage
   - dim_round_count = 4

2. phase_hint = "展开/交锋阶段。建议 discussion_intent 为 contend 或 deepen。"

3. 战略家输出：
   - discussion_intent = "contend"

4. INTENT_TO_PHASE["contend"] → "contention"

5. 参与者 B（惠子）收到：
   【当前情景】：讨论已进入交锋期，阵营清晰，核心矛盾已暴露。
   【合法动作的特殊含义】：
   - Dissent：精准攻击对方推论中的致命漏洞。
   - Extend：在他人论点上推进新一步。
   - Concede：承认对方论点的合理性，但划定你的底线。
   建议动作：Dissent: 指出对方论证中的二分法谬误 / Extend: 从道家角度推进。

6. 惠子选择 Dissent，输出："你把'自由'和'决定'对立起来了……"
```

### 8.3 场景：维度 A 第 4 轮，战略家在维度内切换 Node

```
1. 战略家通过 agenda_updates add + advance 切换到维度 A 内的新 Node
   - 但 parent_stage 仍是 "stage_a"

2. SessionController.advance_round(5)
   - current_stage_id = "stage_a"，last_seen = "stage_a" → 同一 Stage
   - dim_round_count = 5（继续累加，不重置！）

3. phase_hint = "深化/收束阶段。"

4. 讨论继续在交锋/收束状态，不会退回"破题"。
```

---

## 九、配置变更

```yaml
# config/default.yaml 新增

narrative_arc:
  opening_ratio: 0.30        # 破题阶段占比
  contention_ratio: 0.75     # 展开/交锋截止占比
  # 收束阶段 = 1.0 - contention_ratio = 0.25
  deviation_warning_threshold: 2  # 连续偏离几轮后注入警告
```

---

## 十、实现要点总结

| # | 改动 | 文件 | 类型 | 状态 |
|---|------|------|------|------|
| 1 | `compute_arc_thresholds()` 动态阈值计算 | `src/core/narrative_arc.py` | 纯函数 | ✅ 完成 |
| 2 | `phase_hint` 改为维度内轮次驱动 | `src/agents/strategist.py` | prompt 改动 | ✅ 完成 |
| 3 | `ArcDeviationTracker` 偏离计数器 | `src/core/narrative_arc.py` + `session_controller.py` | 新增类 | ✅ 完成 |
| 4 | `INTENT_TO_PHASE` 硬映射 + `build_phase_reflection` 语义相变 | `src/core/narrative_arc.py` | 核心改动 | ✅ 完成 |
| 5 | Soul `arc_postures.yaml` 元数据 | `config/souls/*/arc_postures.yaml` | 新增文件 | ✅ 完成 |
| 6 | Stage 变化检测（单一事实来源） | `src/core/session_controller.py` | 架构改动 | ✅ 完成 |
| 7 | `narrative_arc` 配置项 | `config/default.yaml` + `src/config.py` | 配置 | ✅ 完成 |
| 8 | 破冰者检测（`has_spoken_in_current_dim` 标志位） | `src/core/dimension_state.py` | 小改动 | ✅ 完成 |
| 9 | 语义相变注入 system prompt | `src/llm/prompts.py` + `common_prompts.py` | 改造 | ✅ 完成 |
| 10 | Soul 文件格式统一（modifiers → YAML） | `config/souls/*/modifiers/*.yaml` | 前置改造 | ✅ 完成 |

---

## 十一、运行假设

| 参数 | 假设值 | 说明 |
|------|--------|------|
| 总轮次范围 | 10–30 轮 | 低于 10 轮弧线无意义，超过 30 轮需要更强的维度切换纪律 |
| 维度数 | 3–5 个（含动态） | 含战略家动态添加的节点 |
| 每维度实际轮次 | 3–10 轮 | 取决于维度数和总轮次 |
| 弧线最低可用轮次 | ≥ 3 轮/维度 | 低于此值跳过弧线控制，战略家自由发挥 |

---

## 十二、已知风险与缓解

| # | 风险 | 概率 | 影响 | 缓解 |
|---|------|------|------|------|
| 1 | 战略家持续偏离弧线建议 | 低 | 中 | 偏离计数器 + 警告注入（不强制覆盖） |
| 2 | `default_postures` 匹配质量不佳 | 中 | 中 | 复用现有 `postures/` YAML 架构；Soul 作者人工设计；支持运行时覆盖 |
| 3 | LLM 忽略语义相变指令，仍按原义使用 speech_type | 中 | 中 | 语义相变注入 system prompt 而非 user message（见集成清单 #3） |
| 4 | 最后一个维度被挤压（前面维度用多了轮次） | 中 | 低 | `DimensionDiscipline` 需感知全局剩余轮次 |
| 5 | 回访已搁置维度时弧线是否重置 | 低 | 低 | 当前"变化检测"模式自动归零；如需续接需额外逻辑 |
| 6 | INTENT_TO_PHASE 覆盖缺口——战略家输出非标 intent 时静默 fallback | 中 | 中 | fallback 时写 warning 日志，未知 intent 不硬映射而是由上下文推断 |
| 7 | 三个轮次计数器（global / dim_round_count / rounds_discussed）混用 | 中 | 高 | 集成清单 #6 明确每个组件的读取源 |
| 8 | 短维度（<3 轮）弧线退化 | 低 | 中 | 增加 `min_rounds_for_arc` 配置，低于此值跳过弧线 |

---

## 十三、集成清单——与现有系统的逐项对接

> 实现叙事弧线前，必须逐项确认以下变更。每项标注 **取代**（旧路径移除）、**新增**（纯增量）、**改造**（修改现有逻辑）。

### #1 SessionController：Stage 变化检测取代手动维度同步

| 项目 | 内容 |
|------|------|
| 文件 | `src/core/session_controller.py` |
| 类型 | **改造** |
| 现状 | `advance_round()` 中 `self.dimension.switch_to_next(round_num)` 手动同步 DimensionState 游标 |
| 变更 | 新增 `_last_seen_stage_id: str \| None` 字段。每轮检测 `current_node.parent_stage` 是否变化，变化时自动重置 `dim_round_count=0` 并调用 `dimension.switch_to_next()` |
| 旧路径处理 | **移除** `_check_agenda_switch()` 中的 `self.dimension.switch_to_next()` 调用——统一由 Stage 变化检测驱动 |
| 验证点 | 战略家 `add`+`advance` 跨 Stage 时，`dim_round_count` 归零且 `DimensionState` 游标同步 |

### #2 SessionController：`dim_round_count` 归 DimensionState 管理

| 项目 | 内容 |
|------|------|
| 文件 | `src/core/session_controller.py`, `src/core/dimension_state.py` |
| 类型 | **改造** |
| 现状 | `DimensionState.advance_round()` 已有轮次计数，但只用于 `check_switch_needed()` |
| 变更 | `DimensionState` 暴露 `dim_round_count` 属性，由 Stage 变化检测负责重置。`compute_arc_thresholds()` 读取此值 |
| 不动 | `AgendaNode.rounds_discussed` 继续在 `session_controller.py:195` 递增，用于节点级枯竭判断。两个计数器职责不同，不合并 |
| 验证点 | 同一 Stage 内切换 Node 时 `dim_round_count` 持续累加不归零 |

### #3 语义相变注入位置：system prompt（已确认 ✅）

| 项目 | 内容 |
|------|------|
| 文件 | `src/llm/prompts.py`, `src/core/context_manager.py` |
| 类型 | **改造** |
| 现状 | `_build_phase_reflection()` 的输出注入到 user message 中 |
| 决策 | **注入 system prompt**。在 `DISCUSSION_BEHAVIOR_RULES` 中预留 `{phase_speech_type_guidance}` 占位符，每轮由 `_build_phase_reflection()` 输出填充 |
| 变更细节 | (1) `prompts.py` 的 `DISCUSSION_BEHAVIOR_RULES` 新增占位符 (2) `context_manager.py` 在组装 system prompt 时填充该占位符 (3) Soul 注入、行为规则、语义相变三者均在 system prompt 中，形成统一指令层 |
| 验证点 | 参与者 `speech_type` 分布是否符合阶段预期（破题阶段多 Thesis/Ask，交锋阶段多 Dissent/Extend，收束阶段多 Thesis/Concede） |

### #4 INTENT_TO_PHASE 覆盖缺口处理

| 项目 | 内容 |
|------|------|
| 文件 | `src/llm/prompts.py`（或新建 `src/core/narrative_arc.py`） |
| 类型 | **新增** |
| 现状 | 无 |
| 变更 | `INTENT_TO_PHASE` 硬映射 + fallback 逻辑。当 `discussion_intent` 不在映射表中时：(1) 写 warning 日志 (2) 不硬 fallback 到 `contention`，而是将原始 intent 文本传入 `_build_phase_reflection`，由 prompt 中的上下文推断语义 |
| 验证点 | 故意传入非标 intent（如 `"redirect"`），确认日志输出且参与者行为不异常 |

### #5 `default_postures`：独立 `arc_postures.yaml`（已确认 ✅）

| 项目 | 内容 |
|------|------|
| 文件 | 每个 Soul 的 `config/souls/{name}/arc_postures.yaml`（新建） |
| 类型 | **新增** |
| 现状 | Soul 目录已有 `postures/*.yaml`（通用姿态）和 `strategies/*.yaml`。`core.md` 是纯散文格式 |
| 决策 | **独立文件，不合并进 `postures/`**。`arc_postures.yaml` 专门承载叙事弧线的阶段化姿态建议，与通用姿态库职责不同 |
| 方案 | **不改 `core.md` 格式**。每个 Soul 新增 `arc_postures.yaml`，结构如下：|

```yaml
# config/souls/{name}/arc_postures.yaml
opening:
  - speech_type: Dissent
    hint: "嘲讽问题的平庸前提"
  - speech_type: Thesis
    hint: "抛出极端直觉"
contention:
  - speech_type: Dissent
    hint: "精准攻击逻辑漏洞"
  - speech_type: Extend
    hint: "从新角度推进"
closing:
  - speech_type: Thesis
    hint: "一锤定音"
  - speech_type: Concede
    hint: "承认无法弥合的分歧"
```

| 加载方式 | `Soul` 类新增 `load_arc_postures()` 方法，在 `core.md` 同级目录查找 `arc_postures.yaml`。找不到时返回空 dict（降级为无非对称建议） |
| 与 `postures/` 的区别 | `postures/` 是通用的发言姿态库（如"概念手术""底线提炼"），任何阶段可用；`arc_postures.yaml` 是弧线阶段专属的姿态映射，只在特定阶段激活 |
| 验证点 | 某个 Soul 无 `arc_postures.yaml` 时系统不报错，参与者收到的 prompt 中不含建议动作 |

### #6 轮次计数器读取源规范

系统中存在三个轮次计数器，每个组件**只读取指定的计数器**：

| 计数器 | 归属 | 读取者 | 用途 |
|--------|------|--------|------|
| `round_num`（全局） | Orchestrator | 所有组件 | 日志、transcript 记录 |
| `dim_round_count`（Stage 级） | DimensionState | 战略家（通过 `phase_hint`）、`compute_arc_thresholds()` | 叙事弧线阶段判断 |
| `rounds_discussed`（Node 级） | AgendaNode | SessionController（`_check_agenda_switch`） | 节点级枯竭/超时判断 |

**关键约束重申**：参与者永远不直接读取 `dim_round_count`。战略家是唯一的指挥者。

### #7 `_build_phase_reflection` 中 `is_first_speaker_in_dim` 的实现

| 项目 | 内容 |
|------|------|
| 文件 | `src/core/session_controller.py`, `src/llm/prompts.py` |
| 类型 | **新增** |
| 方案 | `SessionController` 新增 `has_spoken_in_current_dim: bool` 标志位。Stage 变化时重置为 False，第一个非 Pass 发言后置 True。`_build_phase_reflection` 读取此标志 |
| 不用 | 不依赖 `dim_round_count == 0`（Pass 导致误判），不在 ConversationStream 中查 Stage（违反参与者不读 Stage 的原则） |
| 验证点 | 第一个发言者 Pass 后，第二个发言者仍收到"你是本维度的第一位发言者"的提示 |

### #8 `compute_arc_thresholds` 的轮次来源

| 项目 | 内容 |
|------|------|
| 文件 | `src/core/session_controller.py`（或新建 `src/core/narrative_arc.py`） |
| 类型 | **新增** |
| 变更 | `compute_arc_thresholds(max_dim_rounds)` 纯函数，输入取 `min(config.discussion.max_rounds_per_dimension, 该 Stage 内 Node 数 × config.agenda.max_rounds_per_node)`，取实际可能轮次的下界 |
| 配置 | `config/default.yaml` 新增 `narrative_arc` section（见第九章） |
| 新增配置项 | `min_rounds_for_arc: 3`——维度最大轮次低于此值时跳过弧线控制 |

### #9 Soul 文件格式统一（前置任务 — 已完成 ✅）

| 项目 | 内容 |
|------|------|
| 文件 | `config/souls/*/modifiers/*.md` → `*.yaml` |
| 类型 | **改造**（前置，独立于叙事弧线） |
| 状态 | 已派后台 agent 执行，不阻塞主流程 |
| 方案 | 除 `core.md` 保留散文格式外，所有 Soul 子文件统一为 YAML。具体：|

| 文件类型 | 当前格式 | 目标格式 | 说明 |
|----------|---------|---------|------|
| `core.md` | Markdown 散文 | **保留不变** | 人格描述，散文更自然 |
| `cognitive_tendency.yaml` | YAML | **保留不变** | 已是 YAML |
| `strategies/*.yaml` | YAML | **保留不变** | 已是 YAML |
| `postures/*.yaml` | YAML | **保留不变** | 已是 YAML |
| `modifiers/*.md` | Markdown | **改为 YAML** | 将 instruction/trigger 等散文转为结构化字段 |
| `arc_postures.yaml`（新增） | — | YAML | 叙事弧线非对称姿态配置 |

| 验证点 | `Soul.load()` 能同时处理 `core.md`（散文）和其余 YAML 文件 |

### #10 偏离计数器 `ArcDeviationTracker` 的注入点

| 项目 | 内容 |
|------|------|
| 文件 | `src/core/session_controller.py` |
| 类型 | **新增** |
| 变更 | `SessionController` 持有 `ArcDeviationTracker` 实例。每轮在战略家输出 `discussion_intent` 后调用 `check()`，将 warning 注入下一轮的 `phase_hint` |
| 不动 | 战略家的 `StrategyOutputV2` 结构不变——`discussion_intent` 字段已存在 |

### 集成清单总览

| # | 组件 | 类型 | 依赖 |
|---|------|------|------|
| 1 | SessionController Stage 检测 | 改造 | — |
| 2 | DimensionState dim_round_count | 改造 | #1 |
| 3 | 语义相变注入 system prompt | 改造 | — |
| 4 | INTENT_TO_PHASE 覆盖缺口 | 新增 | — |
| 5 | arc_postures.yaml | 新增 | #9 |
| 6 | 轮次计数器读取规范 | 文档 | — |
| 7 | is_first_speaker_in_dim 标志位 | 新增 | #1 |
| 8 | compute_arc_thresholds | 新增 | #2 |
| 9 | Soul 文件格式统一 | 改造 | —（前置） |
| 10 | ArcDeviationTracker | 新增 | #4 |

**建议实现顺序**：#9（前置）→ #1 → #2 → #8 → #4 → #10 → #3 → #7 → #5 → #6（文档收尾）

---

## 十四、与已修复问题的关系

| 已修复 | 与叙事弧线的关系 |
|--------|----------------|
| Bug #1 动态节点幽灵化 | 前置条件——节点可见后战略家才能管理维度内节奏 |
| Bug #2 DimensionState 失控 | 前置条件——维度状态正确后才能追踪维度内轮次（`dim_round_count`） |
| 议程切换同步修复 | 强相关——单一事实来源模式取代了手动同步 |
| 战略家升级 | 强相关——`DimensionDiscipline` 的 `max_rounds_per_dim` 需与弧线联动 |

## 十五、与其他设计文档的交叉引用

| 文档 | 关系 |
|------|------|
| `architecture-v2.md` | 议程图数据结构定义，`AgendaStage`/`AgendaNode` 的基础 |
| `strategist-design.md` | 战略家生命周期，`phase_hint` 和偏离计数器的注入目标 |
| `strategist-upgrade.md` | `DimensionDiscipline` 与弧线阈值的冲突需协调 |
| `agenda-dimension-sync-fixes.md` | 单一事实来源模式取代了漏洞 A/B/C 的手动同步修复 |
| `cognitive-load-optimization.md` | 心智带宽原则与弧线阶段的交互（破题阶段负荷较低） |

---

## 附录：方案迭代记录

| 版本 | 核心观点 | 取舍 |
|------|---------|------|
| v1 | 弧线绑定 Node，硬编码阈值，指令式破题 prompt | 简单但脆弱：Node 切换重置弧线、短维度走不完弧线、大合唱 |
| v1.1 | 弧线绑定 Stage，动态比例阈值，单一事实来源 | 修正了核心脆弱性，但仍是指令式——消灭了 agent 自主性 |
| v1.2 | 姿态库方案（情景广播 + 姿态选项） | 多样性好，但与 speech_type 两层冲突、Token 膨胀、选择疲劳 |
| **v2** | **分离时钟 + 语义相变 + 非对称分发** | **最终方案**：时间信号只喂给战略家，参与者听 intent；speech_type 按阶段重定义语义；Soul 驱动非对称建议 |
