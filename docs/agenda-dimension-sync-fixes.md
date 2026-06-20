# 议程切换与维度状态同步问题修复方案

> 状态：待实现 | 关联会话：s_cbd12fe2 | 日期：2026-06-19

## 问题1：议程切换为何未触发

### 现象

`max_rounds_per_node` 配置为4，但会话中 dim_a_q1 占了10轮，切换机制从未触发。

### 根因分析

`_check_agenda_switch()` 依赖三个规则，逐一排查：

**规则1：轮次超时**
```python
if current_node.rounds_discussed >= agenda_cfg.max_rounds_per_node:
```
- 条件：节点讨论轮数 >= `max_rounds_per_node`（默认4）
- 排查：检查会话配置是否覆盖了默认值，或者 `rounds_discussed` 计数是否正确递增

**规则2：连续低覆盖（最容易失效的地方）**
```python
if anchor_quality in ("ignored", "token"):
```
- 条件：`anchor_quality` 必须是 `"ignored"` 或 `"token"`
- **关键问题**：`anchor_quality` 由记录员（Scribe）的 `analyze_round()` 输出决定
- 如果记录员给出的评价是 `"surface"`（表面回应），或者因解析失败返回默认的 `"unknown"`，该规则**永远不会触发**
- `"surface"` 不在触发条件中——这是一个设计缺陷，"表面回应"和"完全没回应"被区别对待

**规则3：话题枯竭**
```python
if (speeches_since_novel >= agenda_cfg.speeches_since_novel_threshold
        and current_node.rounds_discussed >= agenda_cfg.min_rounds_before_switch):
```
- 条件：必须**同时满足**无新观点轮次 >= 阈值（默认3）**且**节点轮次 >= 最低保底轮次（默认2）
- 如果节点轮次未达到最低保底，即使全场都在重复也不会触发

### 结论

最可能的原因组合：
1. 记录员的 `anchor_quality` 打分停留在 `"surface"` 或默认 `"unknown"`，规则2失效
2. 讨论轮次未达到规则3的 `min_rounds_before_switch`，或者 `speeches_since_novel` 计数不准确
3. 规则1的 `max_rounds_per_node` 可能被运行时配置覆盖为更大的值

### 修复方案

**修复 A：扩大 anchor_quality 触发范围**

```python
# 当前：只在 "ignored" 和 "token" 时触发
if anchor_quality in ("ignored", "token"):

# 改为：包含 "surface"
if anchor_quality in ("ignored", "token", "surface"):
```

"表面回应"持续多轮也应该触发切换——参与者在同一个问题上反复给出浅层回应，说明这个问题没有激起真正的交锋。

**修复 B：记录员打分校验**

确保记录员的 `anchor_coverage` 输出中 `quality` 字段被正确解析。添加回退逻辑：

```python
# 如果记录员未返回有效打分，默认为 "unknown" 并计数
# 连续 2 轮 "unknown" 等同于 "surface" 处理
```

**修复 C：添加日志**

在 `_check_agenda_switch()` 入口添加详细日志，记录每轮的输入参数：

```python
logger.info(
    f"[AgendaSwitch] round={round_num} "
    f"node={current_node.id} rounds_discussed={current_node.rounds_discussed} "
    f"anchor_quality={anchor_quality} novelty={novelty} "
    f"speeches_since_novel={speeches_since_novel}"
)
```

---

## 问题2：DimensionState 在 V2 模式下的用途与同步缺陷

### DimensionState 的残余依赖方

虽然 V2 引入了 AgendaGraph 管理节点，但 DimensionState 仍被以下组件深度依赖：

| 依赖方 | 使用方式 | 影响 |
|--------|---------|------|
| PhaseState | 调用 `get_uncovered_dimensions()` 和 `is_current_covered()` 计算阶段 | 阶段推进可能错误 |
| 拔高信号 | 调用 `check_elevation_needed()` | 拔高信号可能不触发或误触发 |
| RoundDirective | 提取 `current_dimension_id` 和 `current_dimension_label` | 指令中的维度信息与实际讨论不匹配 |
| 覆盖率计算 | `scheduling_state.dimension_coverage_ratio` 基于 DimensionState | 战略家收到错误的覆盖率数据 |

### 漏洞 A：游标永远停留在起点

**位置**：`SessionController.advance_round()` V2 分支

**当前代码**（已修复 Bug #2 后）：
```python
if self.agenda_graph:
    switch, reason = self._check_agenda_switch(...)
    if switch:
        next_node = self.agenda_graph.get_next_node()
        if next_node:
            old_node = self.agenda_graph.get_current_node()
            if old_node:
                self.dimension.record_coverage(
                    old_node.parent_stage or old_node.id,
                    "covered",
                    source="agenda_switch",
                )
            self.agenda_graph.advance_node(next_node.id)
```

**问题**：调用了 `record_coverage()` 但**没有调用 `dimension.switch_to_next()`**。

**后果**：`DimensionState.current_dimension_id` 永远停留在第1个维度。所有后续的 `record_coverage()` 调用都写入同一个维度。

### 漏洞 B："covered" 质量不被 DimensionState 识别

**位置**：`record_coverage()` 传入的 quality 值 vs `get_uncovered_dimensions()` 的判断逻辑

**当前传入**：
```python
self.dimension.record_coverage(
    old_node.parent_stage or old_node.id,
    "covered",  # <--- 这个值
    source="agenda_switch",
)
```

**DimensionState 的判断逻辑**（`get_uncovered_dimensions()`）：
```python
has_real_coverage = any(q in ("deep", "surface") for q in effective)
```

**问题**：`"covered"` 不在 `("deep", "surface")` 中，不被识别为有效覆盖。维度永远不会被标记为"已覆盖"。

### 修复方案

**修复 A：AgendaGraph 推进时同步切换 DimensionState**

```python
if self.agenda_graph:
    switch, reason = self._check_agenda_switch(...)
    if switch:
        next_node = self.agenda_graph.get_next_node()
        if next_node:
            old_node = self.agenda_graph.get_current_node()
            if old_node:
                # 1. 用 DimensionState 能识别的质量标记覆盖
                self.dimension.record_coverage(
                    old_node.parent_stage or old_node.id,
                    "deep",  # 而非 "covered"
                    source="agenda_switch",
                )
                # 2. 同步推进 DimensionState 游标
                self.dimension.switch_to_next(round_num)
            self.agenda_graph.advance_node(next_node.id)
```

**修复 B：确保 quality 值兼容**

`record_coverage()` 的 quality 参数应使用 DimensionState 能识别的值：
- `"deep"` — 深入回应（对应锚点质量 "deep"）
- `"surface"` — 表面回应（对应锚点质量 "surface"）

不要使用 `"covered"` 这个 DimensionState 不认识的值。

**修复 C：添加同步验证日志**

```python
logger.info(
    f"[DimensionSync] AgendaGraph: {old_node.id} -> {next_node.id} | "
    f"DimensionState: {self.dimension.current_dimension_id} -> next | "
    f"Coverage recorded: {old_node.parent_stage} = deep"
)
```

---

## 修复优先级

| 优先级 | 修复项 | 文件 | 影响 |
|--------|--------|------|------|
| P0 | 漏洞 B：quality 值改为 "deep" | session_controller.py | 维度覆盖状态错误 |
| P0 | 漏洞 A：推进时调用 switch_to_next | session_controller.py | 维度游标不前进 |
| P1 | 修复 A：anchor_quality 包含 "surface" | session_controller.py | 议程切换不触发 |
| P1 | **漏洞 C：agenda_updates 跨 Stage 同步** | session_controller.py | 叙事弧线断裂（见下方） |
| P2 | 修复 C：添加详细日志 | session_controller.py | 调试可观测性 |
| P2 | 修复 B：记录员打分校验 | scribe.py / session_controller.py | 打分准确性 |

---

## 漏洞 C：双重事实来源的根本问题

### 问题

漏洞 A 的修复覆盖了 `_check_agenda_switch()` **代码驱动**的切换场景。但战略家可以通过 `agenda_updates`（`add` + `advance`、`park`、`merge` 等）**LLM 驱动**的方式操作议程图，这些路径都可能绕过 `_check_agenda_switch()`，不会触发 `DimensionState.switch_to_next()`。

根本问题是：系统中存在两个独立的事实来源（`AgendaGraph` 和 `DimensionState`），每次操作都需要手动同步。这是一种脆弱的同步模式。

### 修复：单一事实来源 + Stage 变化检测

> 此修复已整合到 `docs/narrative-arc-design.md` v2 的第七章（状态管理：单一事实来源）。
> 核心代码和设计细节请参阅该文档。

V2 模式下，`AgendaGraph` 是唯一的 Stage 事实来源。`DimensionState` 的游标通过检测 `AgendaGraph` 的 Stage 变化来被动更新——不管变化原因是什么（add+advance、park、强制切换、merge），只要 `parent_stage` 变了，`dim_round_count` 自动归零。

### 关联

- 此修复与叙事弧线设计强相关——弧线绑定在 Stage 层面（`dim_round_count`），如果 Stage 切换未正确同步，弧线阶段会错乱
- 详见 `docs/narrative-arc-design.md` 第七章
- 本文件中漏洞 A/B 的旧修复方案已被此模式取代——不再需要在每个代码路径中手动调用 `switch_to_next()`

---

## 测试验证

修复后需要验证的场景：

1. **维度切换触发**：开启 `signal_log`，观察 `_check_agenda_switch()` 每轮的输入参数，确认在第4轮左右触发切换
2. **DimensionState 同步**：切换后检查 `dimension.current_dimension_id` 是否正确更新
3. **覆盖率计算**：检查 `dimension_coverage_ratio` 是否随维度覆盖而增长
4. **PhaseState 推进**：检查讨论阶段是否从 EXPLORATION 正常过渡到 DEEPENING / CONVERGENCE
5. **多维度覆盖**：确认20轮会话中3个维度都能被触及
