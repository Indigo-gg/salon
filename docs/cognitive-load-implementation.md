# 认知负荷优化 v4 实施方案

> 本文档是 `cognitive-load-optimization.md`（v4 最终版）的工程实施计划。
> 每个任务映射到具体的文件、函数和代码行。

---

## 实施任务清单

### 任务 1：追加心智带宽原则到 DISCUSSION_BEHAVIOR_RULES

**文件**：`src/llm/common_prompts.py`
**位置**：第 40-51 行，`DISCUSSION_BEHAVIOR_RULES` 字符串

**当前内容**：3 条底线原则（理解先于回应、角色是滤镜、格式底线）+ 注意事项。

**改动**：在第 3 条底线原则之后、"## 注意"之前，追加第 4 条：

```python
DISCUSSION_BEHAVIOR_RULES = """
## 底线原则（不可违反）

1. **理解先于回应**：...（保持不变）
2. **角色是滤镜，不是枷锁**：...（保持不变）
3. **格式底线**：...（保持不变）
4. **心智带宽**：沙龙讨论是深度对话，不是论文宣读。
   一次只锁定一个核心逻辑谬误或前提进行深入交锋。
   即使该前提由多个人共同持有，你也只能针对这一个靶点进行穿透，
   绝不要在一轮发言中同时开辟两个不同的战场。
   剥离多余的分支，在一轮发言中仅深挖一个核心论点的底层逻辑，
   用日常经验为你的概念做锚定。

## 注意
其他行为指引（如接地性、呼吸感、对位性等）由主持人根据讨论状态动态注入，
你不需要在每一轮都预设执行。
"""
```

**影响范围**：所有使用 `DISCUSSION_BEHAVIOR_RULES` 的 prompt 构建函数
（`build_speak_prompt`、`build_stream_speak_prompt`、`build_moderator_prompt`）。
无需修改这些函数——它们已经引用了这个常量。

**风险**：低。追加规则，不修改现有规则。

---

### 任务 2：为 Soul 数据类增加 role_archetype 字段

**文件**：`src/agents/soul.py`

#### 2a. Soul dataclass 增加字段

**位置**：第 49-65 行，`Soul` dataclass 定义

在 `core_thesis: str = ""` 之后增加：

```python
role_archetype: str = "analyst"  # synthesizer / analyst / provocateur / pragmatist
```

#### 2b. _load_layered 解析 role_archetype

**位置**：第 257-345 行，`_load_layered` 方法

在解析 `core_text` 的 sections 后，从 sections 中提取 `role_archetype`：

```python
# 在 sections.get("core_thesis", ...) 之后
role_archetype = sections.get("角色原型", sections.get("Role Archetype", "analyst")).strip().lower()
# 映射中文到英文
_archetype_map = {"缝合型": "synthesizer", "分析型": "analyst", "挑衅型": "provocateur", "实用型": "pragmatist"}
role_archetype = _archetype_map.get(role_archetype, role_archetype)
```

在 `return cls(...)` 中增加 `role_archetype=role_archetype`。

#### 2c. build_prompt 中使用 role_archetype

**位置**：第 73-118 行，`build_prompt` 方法

当前 `_build_module_prompt` 不感知 `role_archetype`。
需要在构建 prompt 时，如果是 `synthesizer` 且当前是 Extend 类型，
在模块 prompt 末尾追加一条放宽指令：

```python
# 在 build_prompt 的 parts 组装之后、return 之前
if self.role_archetype == "synthesizer" and speech_type and speech_type.lower() == "extend":
    parts.append("\n\n## 缝合例外\n"
                 "你的核心动作是连接多人观点。你可以同时回应多个靶点，"
                 "但必须收敛为一个结论，而不是把所有人的观点再复述一遍。")
```

**风险**：低。新增字段，默认值 "analyst" 不改变现有行为。

---

### 任务 3：在角色配置文件中设置 role_archetype

**文件**：各角色的 `core.md`

需要在每个角色的 `core.md` 中增加一个 `## 角色原型` 段落：

| 角色 | 文件路径 | role_archetype |
|------|---------|:---:|
| 安妮 | `config/souls/annie/core.md` | synthesizer |
| 苏老迪 | `config/souls/sulaodi/core.md` | pragmatist |
| 马格 | `config/souls/marxist/core.md` | analyst |
| 卡尔 | `config/souls/scientist/core.md` | analyst |
| 达文 | `config/souls/philosopher_west/core.md` | analyst |
| 惠子 | `config/souls/philosopher_east/core.md` | analyst |

**注意**：主持人（moderator）通过 `config/roles/moderator_role.md` 配置，不在此列。
记录员（scribe）和战略家（strategist）同理。

每个 `core.md` 在末尾追加：

```markdown
## 角色原型

analyst
```

（或对应的 archetype 值）

**风险**：低。只增加配置，不改变现有逻辑。

---

### 任务 4：为所有策略模块增加"解释阶梯"认知工具

**文件**：每个角色的 `strategies/*.yaml` 文件

需要检查并修改的策略文件（按角色分组）：

- `config/souls/annie/strategies/*.yaml`
- `config/souls/sulaodi/strategies/*.yaml`
- `config/souls/marxist/strategies/*.yaml`
- `config/souls/scientist/strategies/*.yaml`
- `config/souls/philosopher_west/strategies/*.yaml`
- `config/souls/philosopher_east/strategies/*.yaml`

**在每个 yaml 文件的 `tools` 列表末尾追加**：

```yaml
  - id: explanatory_ladder
    condition: "当你准备使用本流派的宏大概念时"
    intent_trigger: ["ground", "bridge", "extend", "thesis", "dissent"]
    position_trigger: ["follow"]
    instruction: |
      当你准备说出一个学术概念时，先问自己：
      "假设坐在你对面的是一位没有该领域专业背景的普通人，
      我能用一句大白话让他听懂这个概念的因果逻辑吗？"
      如果能，用那句大白话直接替代术语进行推演，
      把精确术语放在括号里作为命名点。
      如果不能，放弃使用这个概念，改为向上一个发言者提出一个具体的疑问。
```

**注意**：不需要修改 `_select_tools` 的选择逻辑——
现有的评分机制（intent_trigger +10, position_trigger +5）会自动调度这个工具。
每轮最多选 2 个工具，"解释阶梯"不一定会被选中（稀缺性 = 反模板化）。

**风险**：低。只在 yaml 中追加工具定义，不改代码。

---

### 任务 5：策略模块普适化重写

**文件**：每个角色的 `strategies/*.yaml`

**检查项**：清除所有针对特定话题（如"AI 替代劳动力"）的临时规则，
将 `preamble` 和 `goals` 抽象为通用的论证行为限制。

**需要检查的文件**：与任务 4 相同的策略文件列表。

**具体改动**：需要逐个审查每个 yaml 文件的 `preamble` 和 `goals` 字段，
移除话题特定的表述（如"AI 自动化"、"劳动力市场"等），
替换为通用的论证行为描述。

示例（ask.yaml 普适化）：

```yaml
preamble: |
  当你需要用问题引导讨论、为读者制造喘息空间时使用此策略。
  你的核心动作是：不给结论，而是指出前人论点中的模糊断裂处，
  抛出指向具体细节的真实问题。

goals:
  primary: "通过一个具体的真实提问暴露盲区，提供交锋缓冲"
  taboo: "禁止进行长篇大论，禁止假提问真立论"
```

**风险**：中。需要人工逐个审查，确保普适化后不丢失角色特色。

---

### 任务 6：SchedulingState 增加 consecutive_same_question 计数器

**文件**：`src/core/scheduling_state.py`

#### 6a. 增加字段

**位置**：第 36-76 行附近，在现有字段之后追加：

```python
# 碎步循环检测
consecutive_same_question: int = 0          # current_question 连续未变的轮数
_last_question_hash: str = ""               # 上一轮 current_question 的哈希
```

#### 6b. 增加更新方法

在 `update()` 方法或新增一个专用方法中：

```python
def update_question_tracking(self, current_question: str) -> None:
    """追踪 current_question 是否发生变化。"""
    q_hash = hash(current_question.strip()) if current_question else ""
    if q_hash == self._last_question_hash and current_question:
        self.consecutive_same_question += 1
    else:
        self.consecutive_same_question = 0
    self._last_question_hash = q_hash
```

#### 6c. 调用点

需要找到 `current_question` 被设置或读取的地方，
在每轮结束时调用 `update_question_tracking(current_question)`。

可能的调用点：`src/core/modes/salon.py` 的 `execute_round()` 末尾，
或 `src/core/session_controller.py` 中战略家决策之后。

**风险**：低。纯增量字段和方法，不影响现有逻辑。

---

### 任务 7：碎步循环注入到主持人

**文件**：`src/core/injection_router.py`

在 `_default_rules()` 中追加一条新规则（在现有 7 条之后）：

```python
# 8. 碎步循环检测：current_question 连续 N 轮未变 → 强制维度切换
InjectionRule(
    name="stagnation_alert",
    target="moderator",
    condition=lambda s: s.consecutive_same_question >= 5,
    text_builder=lambda s: (
        f"⚠️ 当前议题已连续 {s.consecutive_same_question} 轮未发生维度切换。"
        f"请在本轮 notice 中强制总结当前讨论状态，并建议战略家切换维度。"
    ),
    priority=11,  # 高于 density_alert 的 10
),
```

**前提**：`RoundSignals` dataclass 需要增加 `consecutive_same_question` 字段。

**文件**：`src/core/round_monitor.py`
**位置**：`RoundSignals` dataclass 定义处

```python
consecutive_same_question: int = 0  # 碎步循环计数
```

在 `RoundMonitor.compute()` 中，从 `SchedulingState` 读取该值并填入 `RoundSignals`。

**风险**：低。新增规则，不影响现有注入逻辑。

---

### 任务 8：熔断机制

**文件**：`src/core/injection_router.py`

在 `_default_rules()` 中追加熔断规则（最高优先级）：

```python
# 0. 熔断机制：readability_score 连续 5 轮 > 0.8 → 主持人直接做翻译
InjectionRule(
    name="circuit_breaker",
    target="moderator",
    condition=lambda s: s.consecutive_high_readability >= 5 and s.readability_score > 0.8,
    text_builder=lambda s: (
        "⚠️ 【熔断】讨论的可读性已连续 5 轮处于极低水平。"
        "请在本轮 notice 中：用不超过 3 句日常语言重新表述"
        "最近讨论的核心分歧，然后抛出一个具体的、接地气的问题"
        "把讨论拉回现实（如："说得更直白一点，这到底是谁在什么时候做了什么决定？"）。"
        "不要要求下一位发言者做概括——你自己来做。"
    ),
    priority=100,  # 最高优先级
),
```

**注意**：现有 `readability_overload` 规则（priority=9）仍然保留，
它在 `consecutive_high_readability >= 3` 时触发较温和的干预。
熔断机制是更极端的兜底（>= 5 且 score > 0.8）。

**风险**：低。高阈值，低频触发。

---

### 任务 9：修复 ReadabilitySignal 的抽象词汇检测

**文件**：`src/core/round_monitor.py`
**位置**：`_calc_abstract_ratio` 方法（第 419-441 行）

**当前逻辑**（第 428-431 行）：

```python
for w in words:
    if w in _ABSTRACT_MARKERS_ZH:
        abstract_count += 1
    # 长度 >= 4 的非人名词也视为偏抽象
    elif len(w) >= 4 and w not in ("我们", "他们", "你们", "大家", "这个", "那个"):
        abstract_count += 1
```

**问题**：`len(w) >= 4` 的规则过于宽泛。
"人工智能"、"数据标注"、"外卖平台"等具体概念也被判定为抽象。
角色可以通过堆砌具体但长的词汇来降低 `abstract_ratio`。

**修复**：删除 `len(w) >= 4` 的兜底规则，只保留 `_ABSTRACT_MARKERS_ZH` 词表匹配。

```python
for w in words:
    if w in _ABSTRACT_MARKERS_ZH:
        abstract_count += 1
```

同时扩充 `_ABSTRACT_MARKERS_ZH` 词表，补充遗漏的抽象词汇。

**风险**：中。删除兜底规则后，`abstract_ratio` 整体会下降，
`readability_score` 也会随之降低。
需要验证现有的 `readability_abstract_threshold`（0.4）和
`readability_consecutive_trigger`（3）是否仍然合理。
可能需要调整阈值。

---

### 任务 10：修复 StorySignal 的故事标记词

**文件**：`src/core/round_monitor.py`
**位置**：`_STORY_MARKERS_ZH` 列表（第 68-73 行）

**当前逻辑**：

```python
_STORY_MARKERS_ZH = [
    "比如", "譬如", "想象一下", "想象一个", "有一个", "曾经", "记得",
    "我认识", "我见过", "我听过", "故事", "案例", "场景",
    "有一次", "那一天", "几年前", "小时候", "昨天",
    "就像", "好比", "打个比方",
]
```

**问题**："比如"、"譬如"等是语言连接词，不是真正的故事标记。
角色可以通过堆砌"比如"来刷 `rounds_since_story` 指标，
让系统误认为讨论中有很多具体故事。

**修复**：将"比如"、"譬如"从 `_STORY_MARKERS_ZH` 中移除，
只保留真正的叙事标记词。

```python
_STORY_MARKERS_ZH = [
    "想象一下", "想象一个", "有一个", "曾经", "记得",
    "我认识", "我见过", "我听过", "故事", "案例", "场景",
    "有一次", "那一天", "几年前", "小时候", "昨天",
    "就像", "好比", "打个比方",
]
```

**风险**：低。移除伪故事标记后，`rounds_since_story` 会更准确，
但整体值会上升。需要验证 `rounds_since_story_trigger` 配置是否仍然合理。

---

### 任务 11：删除节奏调度器（intent_imbalance 规则）

**文件**：`src/core/injection_router.py`
**位置**：`_default_rules()` 中的第 5 条规则

**当前逻辑**（第 127-144 行）：

```python
# 5. 意图失衡：Extend 意图占比过高 → 鼓励不同声音
InjectionRule(
    name="intent_imbalance",
    target="moderator",
    condition=lambda s: (
        s.intent_distribution
        and sum(s.intent_distribution.values()) > 0
        and s.intent_distribution.get("Extend", 0) / sum(s.intent_distribution.values())
            >= cfg.extend_ratio_threshold
    ),
    text_builder=lambda s: (
        f"⚠️ 【意图失衡】最近{sum(s.intent_distribution.values())}轮中"
        f"{s.intent_distribution.get('Extend', 0) / sum(s.intent_distribution.values()):.0%}"
        f"的意图是Extend。"
        f"考虑优先选择Dissent或New_Angle意图的发言者，或在notice中鼓励不同声音。"
    ),
    priority=5,
),
```

**问题**：优化文档 4.1 节明确要求删除节奏调度器。
Extend + Thesis 是讨论的正常状态，不是失衡状态。
连续 5-6 轮的高压交锋可能是最精彩的心流时刻。
强制插入 Ask/Concede 会打断自然节奏。

**修复**：删除此规则。同时删除 `RoundSignals` 中的 `intent_distribution` 和 `consecutive_extend` 字段
（如果它们只被此规则使用）。

**风险**：低。删除规则，不修改现有逻辑。

---

### 任务 12：验证已删除的指标

**检查项**：确认以下指标在当前代码中已不存在或从未实现：

- ~~标点呼吸比~~（删除：会被短句排比刷分）
- ~~超长句占比~~（删除：与现有 long_sentence_ratio 功能重叠）
- ~~主持人通俗度评估~~（删除：LLM 判断不可靠，增加延迟）

**文件**：`src/core/round_monitor.py`

审查 `RoundSignals` dataclass 和所有 `SignalSource` 子类，
确认没有这些指标的实现。

**当前状态**：经代码审查，这些指标在当前代码库中不存在。
`RoundSignals` 包含的字段为：
- density_score, density_trend, consecutive_high_density
- rounds_since_story, rounds_since_anchor
- orphaned_concepts
- consecutive_extend, intent_distribution
- readability_score, abstract_ratio, long_sentence_ratio, readability_entropy, consecutive_high_readability

**结论**：无需删除，这些指标从未实现。

**风险**：无。这是验证性任务，不改代码。

---

### 任务 13：验证传感器与调度器的连接已断开

**检查项**：确认 `readability_alert` 等传感器指标**不进入** `IntentEngine.compute_priority_scores()`。

**文件**：`src/core/intent_engine.py`

审查 `compute_priority_scores()` 函数（第 64-181 行），
确认其输入参数中不包含任何传感器信号。
当前输入：`participants`, `stream`, `scheduling_state`, `strategist_preferred`, `config`。
**确认：不包含传感器信号。连接已天然断开。**

**文件**：`src/core/modes/salon.py`

审查 `_serial_speak()` 和 `_moderator_decide()` 中是否有传感器信号影响发言顺序的逻辑。
需要确认 `signal_system.get_participant_injection()` 的输出只注入到 `round_info`，
不影响发言优先级。

**风险**：无。这是验证性任务，不改代码。

---

## 文件改动总览

| 文件 | 改动类型 | 涉及任务 |
|------|---------|---------|
| `src/llm/common_prompts.py` | 追加规则 | 任务 1 |
| `src/agents/soul.py` | 增加字段 + 解析逻辑 | 任务 2 |
| `config/souls/*/core.md` | 追加角色原型段落 | 任务 3 |
| `config/souls/*/strategies/*.yaml` | 追加认知工具 + 普适化 | 任务 4, 5 |
| `src/core/scheduling_state.py` | 增加字段 + 方法 | 任务 6 |
| `src/core/round_monitor.py` | 增加 RoundSignals 字段 + 修复抽象检测 + 修复故事标记 | 任务 7, 9, 10 |
| `src/core/injection_router.py` | 追加 2 条注入规则 + 删除 1 条规则 | 任务 7, 8, 11 |
| `src/core/modes/salon.py` | 调用 question_tracking | 任务 6 |
| `src/core/intent_engine.py` | 无改动（验证） | 任务 13 |

---

## 实施顺序

按依赖关系排序：

```
任务 1（common_prompts）    ← 无依赖，可独立实施
任务 2（soul.py）           ← 无依赖，可独立实施
任务 3（core.md 配置）      ← 依赖任务 2（需要 role_archetype 字段存在）
任务 4（策略 yaml 工具）    ← 无依赖，可独立实施
任务 5（策略 yaml 普适化）  ← 无依赖，可独立实施
任务 6（scheduling_state）  ← 无依赖，可独立实施
任务 7（碎步循环注入）      ← 依赖任务 6（需要 consecutive_same_question 字段）
任务 8（熔断机制）          ← 无依赖，可独立实施
任务 9（修复抽象检测）      ← 无依赖，可独立实施
任务 10（修复故事标记）     ← 无依赖，可独立实施
任务 11（删除意图失衡规则） ← 无依赖，可独立实施
任务 12（验证已删除指标）   ← 无依赖，可独立实施
任务 13（验证传感器断开）   ← 依赖所有其他任务
```

建议实施顺序：
1. 任务 1 + 2 + 4 + 5 + 9 + 10 + 11 + 12（可并行，互不依赖）
2. 任务 3（依赖任务 2）
3. 任务 6（独立）
4. 任务 7 + 8（依赖任务 6）
5. 任务 13（最终验证）

---

## 测试计划

### 单元测试

- 任务 2：Soul 加载包含 `role_archetype` 的 core.md 后，`role_archetype` 字段值正确
- 任务 2：`build_prompt` 对 `synthesizer` + Extend 类型追加缝合例外
- 任务 6：`update_question_tracking` 在 question 不变时递增计数，变化时重置
- 任务 9：`_calc_abstract_ratio` 对"人工智能"返回 0（不再被误判为抽象）
- 任务 10：`StorySignal` 对包含"比如"的文本不标记为故事

### 集成测试

- 用相同 topic 跑一轮新会话，观察：
  - 角色发言是否出现单靶点约束的效果
  - "解释阶梯"工具是否在合适的时机被选中
  - 碎步循环检测是否正常工作
  - 熔断机制是否在极端条件下触发（可手动调低阈值测试）
  - 意图失衡规则删除后，讨论节奏是否更自然

### A/B 对比

- 新旧会话的人工可读性评分
- 换一个不含苏老迪的角色配置验证 role_archetype 机制
