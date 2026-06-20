# Token 使用分析报告

**会话**: `s_36e8efb2`
**时间**: 2026-06-17 00:46 ~ 04:58（约4小时12分）
**总 tokens**: 2,843,579（prompt 2,170,370 + completion 673,209）
**调用次数**: 448

---

## 一、总体分布

| context_type | 调用次数 | prompt占比 | completion占比 | 平均prompt | 平均completion |
|---|---|---|---|---|---|
| speak | 211 | 59.5% | 47.0% | 6,119 | 1,499 |
| intent | 126 | 10.9% | 23.1% | 1,880 | 1,232 |
| scribe_analyze | 27 | 9.8% | 10.5% | 7,914 | 2,611 |
| moderator | 25 | 8.6% | 4.2% | 7,484 | 1,128 |
| strategy | 19 | 5.5% | 4.5% | 6,340 | 1,595 |
| （空标注） | 30 | 2.9% | 6.4% | 2,132 | 1,438 |
| scribe | 8 | 2.4% | 3.3% | 6,515 | 2,794 |
| episode_summary | 3 | 0.2% | 0.3% | 1,119 | 752 |
| roadmap | 2 | 0.1% | 0.7% | 734 | 2,331 |

---

## 二、问题分析

### 问题 1：Intent completion 偏高 — 23.1% 的输出 token 花在意图判断上

**现象**：126 次 intent 调用，平均 completion 1,232 tokens。Intent 的职责仅是"我是否想发言、方向是什么"，理想输出应在 200-400 tokens。

**根因**（代码层面）：

1. **无输出长度约束**。`generate_intent()` 调用 `llm.chat_structured(messages, HandSignal)` 时未传 `max_tokens` 参数，生效的是 `max(self.max_tokens, 4000)` 即 **4000 tokens 上限**（`src/llm/client.py:393`）。模型没有"写短一点"的指令。

2. **格式化指令误导**。`chat_structured` 注入的通用格式指令提到 `"Keep optional/reasoning fields (review, thought) under 200 characters each"`，但 `HandSignal` 根本没有 `review`/`thought` 字段——这条指令对 intent 无效（`src/llm/client.py:378-379`）。

3. **`scene_context` 和 `search_queries` 无长度限制**。这两个是自由文本字段，LLM 倾向于生成较长的描述性内容和多个搜索词。

4. **重试放大**。`chat_structured` 在解析失败时重试最多 3 次，max_tokens 从 4000 → 7000 → 10000 递增。如果首次输出被截断，后续重试消耗更多 token。

5. **Native thinking 可能计入 completion**。如果 `use_native_thinking` 开启，模型的推理过程会被计入 completion tokens（`src/llm/client.py:237-238`）。

**影响**：23.1% 的 completion token（约 155,000 tokens）用于意图判断，性价比低。

---

### 问题 2：Speak prompt 随轮次线性膨胀 — 从 ~2,500 增长到 ~7,000+

**现象**：211 次 speak 调用消耗了 59.5% 的 prompt token，后期单次 prompt 高达 8,000+ tokens。

**根因**（代码层面）：

`ContextManager.build_context()`（`src/core/context_manager.py:40`）对 prompt 做分层组装，但 **5000 token 预算只覆盖 3 个 section**：

| 层 | 是否受预算约束 | 后期估算 |
|---|---|---|
| system message（soul + 行为规则 + topic） | ❌ 不受约束 | ~1,000 tokens |
| summarized_history（摘要累积） | ✅ 受约束 | ~1,500-2,000 tokens |
| recent_messages（最近2轮） | ✅ 受约束 | ~1,000 tokens |
| whiteboard brief | ✅ 受约束 | ~300 tokens |
| agent_memory（ArgumentStack） | ❌ 不受约束 | ~800 tokens |
| memory_injection（立场图 + 挑战） | ❌ 不受约束 | ~400 tokens |
| action_instruction + GLUE + thinking | ❌ 不受约束 | ~500 tokens |

**5000 token 预算只约束了 ~2,800 tokens 的内容，另外 ~2,700 tokens 完全不受控。**

核心增长向量是 **summarized_history**：
- `ConversationStream.summaries` 是只增不减的列表（`src/memory/stream.py:158`）
- 超过 5 条时的"压缩"只是拼接（`"\n".join(s.text for s in old)`），合并后反而更大（`stream.py:162-169`）
- 20 轮后可能累积 4-5 条摘要，每条 200-400 tokens，总计 1,000-2,000 tokens

---

### 问题 3：Scribe 输出过长 — 单次 completion 最高达 5,208 tokens

**现象**：Scribe 相关调用（scribe + scribe_analyze）共 35 次，completion 占比 13.8%。Top 10 最高 completion 全是 scribe。

**根因**（代码层面）：

1. **`RoundAnalysis` schema 过大**（`src/agents/scribe.py:44-78`）。它包含 `ArgumentSummary[]`、`CoveredDimension[]`、`StanceFlag[]`、health metrics 等多个嵌套结构，JSON schema 注入 prompt 时本身就很大。

2. **`WhiteboardSync` 的 operations 可以很多**（`src/agents/scribe.py:96-100`）。虽然设计上是增量操作，但 scribe 被要求同时评估 8 个 section（current_focus, discussion_phase, consensus, disagreements, surprises, active_concepts, search_materials, concept_load），每个都可能产生 rewrite/add/delete 操作。

3. **Scribe 的 action instructions 冗长**（`src/agents/scribe.py:229-268`）。涵盖白板管理、概念台账维护、证据提取等多个维度的详细指令，且 scribe 每次都接收完整的白板 + 档案 + 摘要 + 最近消息作为上下文。

4. **无显式输出长度限制**。与 intent 相同，`chat_structured` 的 max_tokens 上限为 4000+，且 `RoundAnalysis` 的 `thinking` 字段是自由文本，模型可能写出很长的分析。

---

### 问题 4：30 次空 agent_id 调用 — 成本无法归因

**现象**：30 条记录 agent_id 为空，消耗 ~63,982 prompt + ~43,140 completion tokens。

**根因**：以下调用点未正确设置 token tracker 上下文：

| 调用 | 位置 | 问题 |
|---|---|---|
| `_maybe_summarize()` | `orchestrator.py:384-406` | 只设了 `context_type="summary"`，未设 `agent_id` |
| `_maybe_summarize_episode()` | `salon.py:351-376` | 只设了 `context_type="episode_summary"`，未设 `agent_id` |
| `generate_digest()` | `scribe.py:107-159` | **完全未调用** `set_context()` |
| `generate_overview()` | `scribe.py:161-225` | **完全未调用** `set_context()` |

此外发现一个 **Bug**：`orchestrator.py:549-553` 调用 `ctx.scribe.generate_overview(scribe_ctx, ctx.llm)`，但 `generate_overview` 签名是 `(self, topic, transcript_text, whiteboard_sections, round_count, participant_names, llm)`，参数数量不匹配，运行时会抛 `TypeError`。

---

### 问题 5：Scientist 调用频率偏高（79次 vs 其他63-66次）

**现象**：Scientist 比其他参与者多 13-16 次调用。

**根因**：代码中 **不存在** 任何 per-agent 调度权重或频率参数。所有 agent 共享相同的调度基础设施（`SchedulingState`、silence protection、min_speakers formula）。

偏高的原因在 **LLM 的主观判断**：
- **Moderator LLM** 是最终决策者。它看到每个 agent 的 intent（direction, target, energy）后主观判断谁最有价值。如果 scientist 的 intent 一致显得更有价值（如提供更多证据、有效挑战），moderator 会更频繁地选择它。
- **Strategist 的 `preferred_agents`** 列表可以提升特定 agent 的优先级。如果 strategist LLM 反复推荐 scientist，它会获得更多发言机会。
- **没有发言频率上限**。silence protection 只保底（防止永久沉默），不封顶（不限制高频发言者）。

---

## 三、优化建议

### P0：压缩 Intent 输出（预估节省 ~15% completion）

1. 在 `generate_intent()` 中传入显式 `max_tokens=500`
2. 在 intent prompt 中加入 `"回答必须在 100 字以内"` 的明确约束
3. 考虑用更小/更快的模型做 intent 判断，或改用规则引擎（energy=high 时直接通过，无需 LLM）

### P1：修复 Speak prompt 预算（预估节省 ~10-15% prompt）

1. 将 `_truncate_to_budget` 的覆盖范围扩大，把 agent_memory_text 和 memory_injection 也纳入预算计算
2. 修复摘要压缩逻辑：当 summaries 超过 5 条时，用 LLM 重新摘要而非简单拼接
3. 设定总 prompt 硬上限（如 6000 tokens），超出时从旧到新逐层裁剪

### P1：限制 Scribe 输出长度

1. 在 scribe 的 prompt 中加入 `"每个 operation 的 content 不超过 100 字"` 的约束
2. 为 `RoundAnalysis.thinking` 字段加 `max_length` 约束
3. 考虑将 scribe 的白板同步和深度分析拆成两次调用，分别控制输出长度

### P2：修复空 agent_id 标注

1. 在 `_maybe_summarize()` 中补充 `agent_id="system"`
2. 在 `_maybe_summarize_episode()` 中补充 `agent_id="system"`
3. 在 `generate_digest()` 和 `generate_overview()` 中补充 `set_context(agent_id="scribe", context_type="digest/overview")`
4. 修复 `generate_overview()` 的调用参数不匹配 Bug

### P2：均衡 Agent 调度频率

1. 在 moderator prompt 中加入频率平衡指令："如果某个 agent 在最近 5 轮中发言次数超过平均值的 1.5 倍，优先选择其他 agent"
2. 或在 `SchedulingState` 中加入发言频率软上限，超过阈值时降权

---

## 四、Token 成本估算

以 mimo-v2.5-pro 常见定价（假设 ¥0.01/1K tokens）：

| 项目 | Tokens | 估算成本 |
|---|---|---|
| 本次会话总计 | 2,843,579 | ~¥28.4 |
| 其中 Intent 浪费（可优化） | ~100,000 completion | ~¥1.0 |
| 其中 Speak prompt 膨胀（可优化） | ~200,000 prompt | ~¥2.0 |
| 其中 Scribe 过长输出（可优化） | ~30,000 completion | ~¥0.3 |

可优化总量约 ¥3.3/次会话（~12%），主要收益来自 intent 和 speak prompt。
