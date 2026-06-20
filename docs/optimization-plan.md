# Salon 讨论系统优化方案

> 基于首场 30 轮讨论的复盘诊断，针对已实现架构提出的针对性优化。
> 每条方案附带：问题定位 → 方案设计 → 是否解决 → 通用性 → 局限性 → 复杂度评估。

---

## 设计原则

在进入具体方案之前，先确立四条约束：

1. **代码 > LLM**：能用代码规则解决的问题不交给 LLM 判断。LLM 的输出是不可控的，代码的阈值是可调的。
2. **增量修改 > 重构**：优先在现有架构（DimensionState、SchedulingState、Soul 三层）上做增量扩展，不推翻已有设计。
3. **可观测 > 可干预**：先让系统能"看到"问题（信号增强），再让它能"纠正"问题（干预机制）。看不到问题就无法干预。
4. **最少新增概念**：每引入一个新概念（新状态、新阈值、新模块），都要证明它不能被现有概念替代。

---

## 问题一：讨论在单一维度停留过久（20 轮）

### 问题定位

首场讨论从 R8 到 R28 停留在"怒江峡谷最后一公里"上整整 20 轮。DimensionState 有四个切换信号，但全部未能触发：

- **Rule 1（轮次超限）**：`max_rounds_per_dimension` 的默认值可能过高（或未设置）。
- **Rule 2（锚点质量低）**：讨论并非"质量低"——它在自己的维度内讨论得很深入，anchor_quality 持续为 `surface` 或 `deep`，不会触发。
- **Rule 3（新颖性低）**：`speeches_since_novel >= 3` 的阈值需要连续 3 轮无新概念。但在"怒江峡谷"维度内，每轮都在讨论不同的微方案（短信、广播、按钮……），concept_turnover 不低，novelty 不会连续 3 轮低于阈值。
- **Rule 4（互动密度低）**：讨论很激烈，互动密度不低。

**根本原因：** 四个信号都只衡量"讨论质量是否下降"，不衡量"讨论是否偏离原题的全局覆盖"。一个维度可以高质量地讨论 20 轮，同时完全忽略其他维度。

### 方案：增加维度驻留计数器 + 硬上限

在 `DimensionState` 中新增一个简单计数器 `dim_round_count`（已存在），并在 `check_switch_needed()` 中增加一条最高优先级规则：

```
Rule 0 (新增): dim_round_count >= soft_limit → 触发"拔高"信号（不是切换）
Rule 1 (修改): dim_round_count >= hard_limit → 强制切换
```

**"拔高"信号（Rule 0）的含义：** 不切换维度，而是向战略家注入一个特殊指令——"当前维度已讨论 N 轮，请生成一个从当前细节中抽象出更高层原则的问题，将讨论从操作层拉回方法论层"。

**"强制切换"（Rule 1）的含义：** 与现有 Rule 1 相同，但 hard_limit 应设置为一个更紧的值。

**阈值建议：**

```
soft_limit = max(5, total_rounds * 0.15)   # 总轮次的 15%，30 轮 → 5 轮
hard_limit = max(8, total_rounds * 0.25)   # 总轮次的 25%，30 轮 → 8 轮
```

**实现位置：** `src/core/dimension_state.py` 的 `check_switch_needed()` 方法。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 解决。5 轮后注入"拔高"信号，8 轮后强制切换。20 轮停留不可能发生。 |
| **通用性** | ✅ 好。阈值按总轮次比例计算，10 轮短讨论和 50 轮长讨论都能自适应。 |
| **局限性** | ⚠️ "拔高"信号的效果依赖战略家 LLM 的执行质量。如果战略家生成的"拔高问题"不好，讨论仍然会在同一层面打转。需要配合问题二的方案。 |
| **复杂度** | 🟢 低。仅在 `check_switch_needed()` 中增加一条 if 分支和一个新返回值（`"elevate"` 信号）。 |

---

## 问题二：战略家 moderator_notice 重复

### 问题定位

首场 R1-R8 的 moderator_notice 全部是同一句话："讨论中抽象概念比例较高，请发言者关联具体场景或例子"。原因是：

1. 战略家的 prompt 中没有"你上一轮说了什么"的信息。每轮都是独立调用。
2. 当讨论状态相似时（抽象概念比例持续高），LLM 会生成相似的输出。
3. 没有去重机制。

### 方案：注入近期 notice 历史 + 去重约束

**改动 1：** 在 `decide_strategy()` / `decide_strategy_v2()` 的 prompt 中，增加一段"近期 moderator_notice 记录"：

```
## 近期主持人通知（避免重复）
R3: "讨论中抽象概念比例较高，请关联具体场景"
R5: "讨论中抽象概念比例较高，请关联具体场景"
R7: "讨论中抽象概念比例较高，请关联具体场景"

⚠️ 你本轮的通知内容必须与以上三条不同。如果需要继续强调同一方向，换一种表达或换一个切入点。
```

**改动 2：** 在 `StrategyOutput` / `StrategyOutputV2` 的 prompt 指令中，增加一条约束：

> "你的 moderator_notice 必须与最近 3 轮的通知内容不同。如果你认为需要继续施加同方向的压力，必须换一种具体的切入点——例如从'关联场景'换为'用一个你自己的经历来说明'。"

**实现位置：**
- `src/agents/strategist.py`：在 prompt 组装中注入 `recent_notices` 列表。
- `src/core/modes/salon.py`：在 `_strategist_decide()` 中维护一个 `recent_notices` 队列（长度 3-5），每轮追加新 notice。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 解决重复问题。LLM 收到"不要重复"的显式约束后，会生成不同的表达。 |
| **通用性** | ✅ 好。适用于任何会产生重复输出的 LLM 调用场景。 |
| **局限性** | ⚠️ 如果讨论状态确实没变（持续抽象），战略家可能被迫生成质量较低的差异化通知。但这比重复通知好——至少对参与者来说不是噪音。 |
| **复杂度** | 🟢 低。维护一个长度为 3-5 的 list，每轮 append 一次。在 prompt 中多加 5 行文本。 |

---

## 问题三：路线图遗漏原题的一半

### 问题定位

原题是"年轻人何去何从 & 分配制度如何"，但 `initialize_roadmap()` 生成的路线图只覆盖了"分配制度"。原因是：

1. LLM 在生成路线图时，倾向于选择最容易展开为政策讨论的维度。
2. "年轻人何去何从"（身份认同、意义建构）是一个更抽象、更难操作化的维度，LLM 可能认为它不适合做独立维度。
3. 路线图生成后没有校验机制来检查"是否覆盖了原题的所有子问题"。

### 方案：两步路线图生成 + 覆盖校验

**改动 1：将路线图生成拆为两步**

第一步（分解）：要求 LLM 先将话题分解为 3-5 个独立子问题，不考虑可讨论性，只考虑覆盖性。

```
请将以下讨论话题分解为 3-5 个独立的子问题。
要求：每个子问题必须是原题的一个不可省略的方面。
不要考虑"是否容易讨论"，只考虑"是否完整覆盖了原题"。

话题: {topic}

输出格式:
- 子问题 1: ...
- 子问题 2: ...
- ...
```

第二步（路线图化）：将子问题作为 mandatory_dimensions 的输入，要求 LLM 为每个子问题生成 `core_question`、`why_mandatory`、`escape_valves`。

**改动 2：增加覆盖校验**

在 `QualityGate.validate_roadmap()` 中增加一条规则：检查路线图的维度标签是否覆盖了原题的关键名词。如果原题包含两个明显的子问题（如"年轻人何去何从"和"分配制度"），但路线图只覆盖了一个，生成 warning。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 大部分解决。两步生成强制 LLM 先考虑覆盖性再考虑可讨论性。 |
| **通用性** | ✅ 好。任何话题都能先分解再路线图化。 |
| **局限性** | ⚠️ 覆盖校验用关键词匹配，不完美。"年轻人何去何从"可能被翻译为"青年发展路径"，关键词匹配会失败。但作为 warning（不是 block），漏报的代价可接受。 |
| **复杂度** | 🟡 中。需要修改 `initialize_roadmap()` 的 prompt 结构（拆为两步），以及 `QualityGate` 的校验逻辑。不引入新概念，只是改变生成流程。 |

---

## 问题四：维度切换时的"语境断层"

### 问题定位

当 DimensionState 强制切换维度时，角色的 context window 中仍然充满上一个维度的细节内容。新维度的第一轮发言会出现"前半段响应新话题，后半段被旧词汇拉回去"的语境割裂。

现有机制：`RoundDirective.previous_dimension_summary` 由 scribe 的 `convergence_hint` 填充。但 convergence_hint 通常只是"讨论在 X 问题上达成了 Y 共识"一句话，不足以桥接到新维度。

### 方案：注入结构化过渡摘要

在维度切换时（`should_switch_dim == True`），由代码生成一段结构化的过渡文本，注入到所有角色的 context 中（作为 system message 的一部分）：

```
## 维度过渡

上一轮讨论焦点: {previous_dimension_label}
已达成的共识: {consensus_from_whiteboard}
未解决的分歧: {disagreements_from_whiteboard}

本轮讨论焦点: {new_dimension_label}
核心问题: {new_dimension_core_question}

请将你的发言从上一个议题自然过渡到新议题。不要重复上一个议题的细节。
```

**数据来源：**
- `consensus_from_whiteboard`：从 whiteboard 的 `consensus` section 提取。
- `disagreements_from_whiteboard`：从 whiteboard 的 `disagreements` section 提取。
- `previous_dimension_label` / `new_dimension_label` / `new_dimension_core_question`：从 AgendaGraph 或 DimensionState 获取。

**实现位置：** `src/core/modes/salon.py` 的 `execute_round()` Phase 0 中，当 `should_switch_dim` 为 True 时，组装过渡文本并注入 `ctx.transition_context`。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 缓解。结构化过渡摘要比主持人一句话更有力——它同时提供了旧维度的结论（精简版）和新维度的方向，LLM 可以用它来桥接。 |
| **通用性** | ✅ 好。任何维度切换都会产生过渡摘要，不依赖特定话题。 |
| **局限性** | ⚠️ 不能完全消除语境断层。如果旧维度的 context 有 20 轮深度讨论，一段过渡摘要无法完全覆盖旧 token 的注意力权重。但这已经是"在不删除历史 context 的前提下"能做到的最好方案。 |
| **复杂度** | 🟢 低。只在维度切换时组装一段文本。whiteboard 数据已有，不需要新采集。 |

---

## 问题五：苏老迪的"否定螺旋"

### 问题定位

苏老迪的所有策略工具（dissent.yaml 的三个 CognitiveTool）都是解构性的：日常反例、朴素质疑、泡沫刺破。没有任何建设性工具。这导致：

1. 讨论前半程：苏老迪的否定是健康的批判力量。
2. 讨论后半程（需要收敛时）：苏老迪仍然在否定，变成收敛的结构性阻力。
3. 即使让苏老迪使用 thesis.yaml，他的 core.md 仍然会把他拉回否定模式。

### 方案：为苏老迪增加收敛策略 + core.md 收敛模式

**改动 1：新增 `strategies/bottom_line.yaml`**

```yaml
preamble: "你正在从否定中提炼底线。你反对了这么多轮，现在要找出你真正同意的东西。"

cognitive_tools:
  - intent: crystallize
    position: rejoin
    tool: "从你之前的反对意见中，提炼出一个你真正同意的底线原则。不是妥协，是你发自内心认为对的东西。"
  - intent: ground
    position: follow
    tool: "用一个具体的例子来说明这个底线原则为什么是对的。"

tones:
  - energy: low
    position: rejoin
    tone: "语速放慢，像是在对自己确认一件事。不争辩，只陈述。"

goals:
  primary: "给出一个你真正同意的立场，不是妥协，是底线。"
  taboo: "不要否定别人的方案。只说你自己的底线是什么。"
```

**改动 2：在苏老迪的 `core.md` 中增加收敛模式指引**

在"边界感"部分追加：

```markdown
## 收敛模式

当主持人或战略家明确发出收敛信号（moderator_notice 中出现"收敛"/"总结"/"底线"等词），
或者你感觉到讨论即将结束时，切换到收敛模式：

- 不再质疑别人的方案
- 从你之前所有的反对意见中，提炼出一个你真正同意的底线
- 用"至少有一件事我是同意的：……"开头
```

**触发机制：** 不需要新代码。当战略家的 `discussion_intent` 为 `establish` 或 `synthesize` 时，Soul 的 Layer 2 会加载 `convergence.md` modifier。苏老迪的 `bottom_line.yaml` 会被 `crystallize` intent 触发（现有机制）。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 解决。给苏老迪一个建设性出口，让他在收敛阶段有事可做。 |
| **通用性** | ✅ 好。任何"批判者"角色都可以用同样的模式——先否定后提炼底线。 |
| **局限性** | ⚠️ 苏老迪是否真的会切换到 bottom_line，取决于 LLM 对 core.md 收敛模式指引的遵从度。如果 LLM 无视收敛信号继续否定，这个方案就失效。但 core.md 的约束力从首场表现看是够强的。 |
| **复杂度** | 🟢 低。新增一个 yaml 文件 + 在 core.md 中追加 10 行。不需要改代码。 |

---

## 问题六：安妮的缝合边界失效

### 问题定位

安妮的 core.md 中写了"如果讨论正处于激烈的实质性交锋中……你不需要此时介入缝合"，但她几乎每一轮都在缝合。原因是：

1. "不需要"是一个弱约束——LLM 可以忽略。
2. "激烈的实质性交锋"是一个模糊标准——LLM 难以判断。
3. 缝合是安妮的默认模式，没有明确的"不缝合时做什么"的指引。

### 方案：将边界规则从"不需要"改为"禁止"，并给出替代行为

**修改安妮的 `core.md` 边界感部分：**

```markdown
## 边界感

以下情况禁止缝合：
- 两位参与者正在就一个具体事实或逻辑进行直接交锋（你看到 A 说"你错了"，B 回应"我的证据是……"）
- 讨论刚进入一个新维度，还没有人充分展开立场
- 你上一轮已经缝合过

不缝合时，你应该：
- 提出一个新角度（new_angle）
- 追问一个被忽略的细节（ask）
- 用自己的专业知识补充一个论据（extend）
```

**效果：** 将"不需要"升级为"禁止"，并给安妮三个明确的替代行为。这样安妮在不该缝合时有事可做，而不是被迫缝合。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 大部分解决。"禁止"比"不需要"约束力强得多。三个替代行为给安妮提供了出口。 |
| **通用性** | ✅ 好。任何"协调者"角色都可以用同样的边界规则模式。 |
| **局限性** | ⚠️ "直接交锋"的判断仍然依赖 LLM。如果 LLM 判断错误，安妮可能在该缝合时不缝合，或在不该缝合时缝合。但有规则总比没规则好。 |
| **复杂度** | 🟢 低。只修改 core.md 中的边界感部分。不需要改代码。 |

---

## 问题七：角色 modifiers/strategies 结构同构

### 问题定位

五个角色共享完全相同的六个 modifiers 和完全相同的六个 strategies。角色之间的差异只靠 core.md 的 10 行文字维持。当 modifiers 和 strategies 的权重远大于 core.md 时，角色差异被稀释。

### 方案：差异化策略文件集

不是所有角色都需要全部六个策略文件。根据角色特性，为每个角色定制不同的策略组合：

| 角色 | 保留的策略 | 新增/替换 | 删除 |
|------|-----------|----------|------|
| 苏老迪 | ask, dissent, concede | bottom_line（替换 thesis） | thesis, extend, new_angle |
| 安妮 | extend, thesis, new_angle | structural_gap（替换 dissent） | dissent, concede |
| 卡尔 | thesis, dissent, ask | （保留全部） | — |
| 达文 | extend, ask, new_angle | （保留全部） | — |
| 马格 | thesis, new_angle, concede | （保留全部） | — |

**关键设计：** 删除某个角色的策略文件后，`soul.py` 的 `build_prompt()` 在找不到对应 strategy_module 时，应该 fallback 到一个通用的最简策略（而不是崩溃）。当前代码中，如果 key 不在 `strategy_modules` dict 中，`_build_module_prompt()` 不会被调用，角色只使用 core_text + modifiers。这已经是安全的 fallback 行为——不需要额外代码。

**但需要一个改动：** 在 `soul.py` 的 `_load_layered()` 中增加启动时校验——打印 warning 列出"哪些策略文件在 DESIGN_GUIDE 中推荐但实际缺失"，帮助设计者检查遗漏。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 解决。差异化策略集让角色在策略层面有实质性差异，而非只靠 core.md。 |
| **通用性** | ✅ 好。每个角色的策略集独立配置，不依赖其他角色。 |
| **局限性** | ⚠️ 如果战略家指派某个角色使用被删除的策略（如让苏老迪用 thesis），当前代码会 fallback 到纯 core_text，角色可能表现得不够精细。需要配合问题八的映射机制。 |
| **复杂度** | 🟡 中。需要为每个角色设计策略组合（内容创作），以及在 soul.py 中增加启动校验（少量代码）。 |

---

## 问题八：策略文件缺失时的 fallback 机制

### 问题定位

如果为安妮删除了 `dissent.yaml` 并新增了 `structural_gap.yaml`，但 `participant.py` 的 intent-to-strategy 映射逻辑仍然按 `dissent` 去查找，`structural_gap.yaml` 永远不会被触发。

### 方案：在 Soul 中增加策略别名映射

在每个角色的目录中新增一个可选的 `strategy_aliases.yaml`：

```yaml
# 安妮的策略别名映射
aliases:
  dissent: structural_gap    # 当请求 dissent 时，使用 structural_gap
  concede: extend            # 当请求 concede 时，使用 extend
```

在 `soul.py` 的 `build_prompt()` 中，查找 strategy_module 时，先查 aliases 再查实际模块：

```python
def _resolve_strategy_key(self, speech_type: str) -> str:
    aliases = self._strategy_aliases  # 从 strategy_aliases.yaml 加载
    return aliases.get(speech_type, speech_type)
```

**Fallback 链：** `speech_type` → aliases 映射 → 查找 strategy_modules → 找不到则只用 core_text。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 解决。别名映射让自定义策略名能被正确路由。 |
| **通用性** | ✅ 好。每个角色独立配置别名，不影响其他角色。 |
| **局限性** | ⚠️ 增加了一层间接性。如果别名配置错误（如循环映射），可能导致意外行为。但启动时校验可以捕获这类问题。 |
| **复杂度** | 🟢 低。新增一个可选 yaml 文件 + soul.py 中 5 行路由代码。 |

---

## 问题九：讨论健康度监控缺失

### 问题定位

当前系统有三层防御（信号系统 → 主持人 LLM → SchedulingState 硬规则），但没有一个直接衡量"讨论是否偏离原题全局覆盖"的指标。所有信号都是局部的（当前维度内的质量），不是全局的。

### 方案：增加维度覆盖率指标

在 `SchedulingState` 中新增一个字段：

```python
dimension_coverage_ratio: float  # 已覆盖维度数 / 总维度数
```

在 `SessionController.advance_round()` 中，每轮更新：

```python
covered = sum(1 for dim in dimensions if dim.coverage_quality in ("deep", "surface"))
self.dimension_coverage_ratio = covered / len(dimensions)
```

**使用方式：**

1. **PhaseState 的阶段转换参考：** 如果 `round_num > total_rounds * 0.7` 且 `dimension_coverage_ratio < 0.5`，强制从 EXPLORATION 切换到 DEEPENING（加速收敛，放弃未覆盖维度）。
2. **战略家的输入：** 在 strategist prompt 中注入 `dimension_coverage_ratio`，让战略家知道"我们还有多少维度没覆盖"。
3. **日志和可观测性：** 每轮输出维度覆盖率，让运维者能实时看到讨论的全局进展。

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 提供了全局视角。不直接解决问题，但让问题变得可见。 |
| **通用性** | ✅ 好。任何多维度讨论都能用这个指标。 |
| **局限性** | ⚠️ 覆盖率依赖 scribe 的 `RoundAnalysis.covered_dimensions` 的准确性。如果 scribe 判断错误，覆盖率也不准。但作为趋势指标，偶尔的误判不影响大局。 |
| **复杂度** | 🟢 低。一个 float 字段 + 一行计算逻辑。 |

---

## 问题十：Scribe 的 RoundAnalysis 缺少"讨论健康度"字段

### 问题定位

Scribe 的 `RoundAnalysis` 提取了 arguments、new_angles、covered_dimensions、convergence_hint，但缺少以下关键信息：

1. 讨论是否在同一抽象层级上停留过久
2. 角色的论点是否在重复
3. 讨论是否偏离了原题的核心关切

### 方案：在 RoundAnalysis 中增加三个字段

```python
class RoundAnalysis(BaseModel):
    # ... 现有字段 ...

    # 新增
    abstraction_drift: str  # "ascending" | "stable" | "descending"
    # 描述：讨论的抽象层级是否在变化。如果连续 N 轮都是 descending（越来越细节），需要拔高。

    repetition_flag: bool
    # 描述：本轮的核心论点是否与前一轮高度重叠。用于辅助 DimensionState 的 novelty 判断。

    topic_relevance: str  # "on_topic" | "tangent" | "off_topic"
    # 描述：本轮讨论是否仍然围绕原题的核心关切。
```

**Scribe 的 `analyze_round()` prompt 中增加对应指令：**

> 判断本轮讨论的抽象层级相比前一轮是上升（从细节中提炼原则）、稳定还是下降（进一步深入细节）。
> 判断本轮的核心论点是否与前一轮高度重叠。
> 判断本轮讨论是否仍然围绕原题的核心关切。

**使用方式：**

- `abstraction_drift == "descending"` 连续 3 轮 → 注入"拔高"信号
- `repetition_flag == True` 连续 2 轮 → 增加 novelty 信号的权重
- `topic_relevance == "off_topic"` → 强制维度切换

### 评估

| 维度 | 评价 |
|------|------|
| **是否解决** | ✅ 提供了比现有 novelty 更精细的信号。 |
| **通用性** | ✅ 好。任何讨论都能判断抽象层级和话题相关性。 |
| **局限性** | ⚠️ 三个新字段的准确性全部依赖 scribe LLM 的判断。scribe 可能误判抽象层级（比如把"政策细节"和"哲学原理"混为一谈）。但作为辅助信号，误判的代价可接受。 |
| **复杂度** | 🟡 中。需要修改 `RoundAnalysis` 模型、`analyze_round()` 的 prompt、以及下游消费者（DimensionState、SchedulingState）。 |

---

## 实施优先级

按"投入产出比"排序：

### P0：立即实施（高影响、低成本）

| 编号 | 方案 | 改动量 | 影响 |
|------|------|--------|------|
| 1 | 维度驻留计数器 + 硬上限 | dimension_state.py 10 行 | 直接解决 20 轮停留问题 |
| 2 | 近期 notice 去重 | strategist.py + salon.py 15 行 | 消除重复通知 |
| 3 | 苏老迪 bottom_line.yaml + 收敛模式 | 新 yaml + core.md 追加 | 消除否定螺旋 |
| 4 | 安妮边界规则强化 | core.md 追加 | 恢复缝合边界 |

### P1：短期实施（高影响、中等成本）

| 编号 | 方案 | 改动量 | 影响 |
|------|------|--------|------|
| 5 | 维度切换过渡摘要 | salon.py 30 行 | 缓解语境断层 |
| 6 | 差异化策略文件集 | 删除/新增 yaml 文件 | 角色差异化 |
| 7 | 维度覆盖率指标 | scheduling_state.py 5 行 + session_controller.py 3 行 | 全局可观测 |

### P2：中期实施（中等影响、中等成本）

| 编号 | 方案 | 改动量 | 影响 |
|------|------|--------|------|
| 8 | 两步路线图生成 | strategist.py prompt 改动 | 覆盖性提升 |
| 9 | 策略别名映射 | soul.py 10 行 + 新 yaml | 自定义策略路由 |
| 10 | RoundAnalysis 健康度字段 | scribe.py prompt + model + 下游 | 信号增强 |

---

## 不做的事情（以及为什么）

### ❌ 不增加 Domain Modifiers 层

**原因：** 从首场 session 看，角色的人格在话题切换时是稳定的。core.md 的约束力足够。增加 domain modifiers 层会引入人格解离风险（风险三），且需要维护 `modifiers/domain/*.md` 的内容和触发逻辑——复杂度高，收益不确定。

**替代方案：** 如果未来确实需要，可以复用现有的 `scene_context` 机制——在 hand_signal 的 `scene_context` 字段中标注当前讨论领域，让 modifiers 的 `_should_load_modifier()` 根据领域做更细粒度的匹配。不需要新概念。

### ❌ 不做历史语境剪枝

**原因：** 删除 context window 中的历史内容会破坏讨论的连贯性——角色不知道"我们刚刚达成了什么共识"或"我们刚刚否定了什么方案"。LLM 对 context 的依赖是全局的，剪枝的副作用不可控。

**替代方案：** 用"过渡摘要"（方案四）代替剪枝——保留历史 context，但注入一段精简的桥接文本，让 LLM 有新旧维度的对比锚点。

### ❌ 不做战略家 prompt 大瘦身

**原因：** 从首场 session 看，战略家的主要问题不是"prompt 太长导致注意力衰减"，而是"缺少近期 notice 历史导致重复"和"缺少维度覆盖率导致全局视野缺失"。这两个问题用增量改动（方案二和方案七）就能解决，不需要大改 prompt 结构。

**如果未来需要瘦身：** 采用渐进式——每次 session 后记录战略家的输出质量，逐步移除被证明无用的约束。不一次性大改。

### ❌ 不在 Soul 中增加"知识调取策略"模块

**原因：** "知识调取策略"（Knowledge Mapping）告诉角色"当话题偏离你的主场时怎么切入"。但当前架构中，角色的切入方式已经由 Layer 1（strategies/*.yaml）和 Layer 2（modifiers/*.md）共同决定——`_should_load_modifier()` 根据 `discussion_intent` 和 `scene_context` 动态选择 modifier。如果 modifier 的内容写得足够好（告诉角色在非主场话题上怎么切入），就不需要一个额外的"知识调取策略"模块。

**替代方案：** 在每个角色的 `away_ground.md` modifier 中增加更具体的"非主场切入方式"指引。这利用了现有机制，不引入新概念。

---

## 总结：改动量估算

| 子系统 | 新增/修改文件 | 代码行数（估算） |
|--------|-------------|----------------|
| DimensionState | dimension_state.py 修改 | ~15 行 |
| Strategist | strategist.py 修改 | ~20 行 |
| Salon | salon.py 修改 | ~35 行 |
| Soul | soul.py 修改 | ~10 行 |
| SchedulingState | scheduling_state.py 修改 | ~5 行 |
| Scribe | scribe.py 修改 | ~15 行 |
| Soul 配置 | 6 个 yaml/md 文件新增/修改 | ~100 行文本 |
| **合计** | **~7 个代码文件 + ~6 个配置文件** | **~100 行代码 + ~100 行配置** |

核心思想：**在现有架构上做精准的增量修补，而不是引入新的子系统。** 现有的三层防御（信号系统 → 主持人 LLM → SchedulingState 硬规则）架构是正确的，问题出在信号不够精细、阈值不够紧、角色配置不够差异化。这些都是调参和配置问题，不是架构问题。
