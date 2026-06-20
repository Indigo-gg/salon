# 战略家（Strategist）设计方案

## 1. 概述

战略家是多智能体对话系统中的核心协调组件，负责确保讨论的全面性和深度。战略家是"议题守护者，不是即兴配合者"，通过维度管理防止讨论过早收敛到单一维度，确保覆盖所有核心维度。

### 核心定位

- **不发言**：不参与讨论内容
- **不选人**：只提建议，最终选人由战术调度层决定
- **不发通知**：主持人通知只做传递
- **不评判观点对错**：只关注维度覆盖率，不关注论证质量

## 2. 核心职责

### 2.1 开局生成讨论路线图

从讨论话题提取 3-4 个必须覆盖的维度，生成 `DiscussionRoadmap` 对象，包含维度序列和核心问题。路线图在会话期间保持不变。

### 2.2 每轮对照路线图检查进度

决定是否切换维度（但维度切换由代码状态机决定），确保讨论覆盖所有核心维度。

### 2.3 生成锚定问题

具体、有争议、与当前维度对齐的问题，引导参与者深入讨论。

### 2.4 生成主持人场控通知

传递给主持人，主持人只做传递，不做内容判断。

## 3. 生命周期

### 3.1 初始化阶段

在沙龙模式启动时，战略家在 `salon.py` 的 `setup()` 方法中初始化：

```python
# 战略家初始化
ctx.strategist = TopicStrategist("strategist", "", ctx.config)
ctx.strategist.name = "战略家"
ctx.strategist.role = "strategist"
if strategist_role_text:
    ctx.strategist.soul.inject_role(strategist_role_text)

# 初始化讨论路线图（开局一次性）
self._init_roadmap(ctx)
```

### 3.2 路线图初始化

`_init_roadmap()` 方法调用战略家的 `initialize_roadmap()`：
- 从讨论话题提取 3-4 个必须覆盖的维度
- 生成 `DiscussionRoadmap` 对象
- 路线图在会话期间保持不变

### 3.3 每轮决策

在 `execute_round()` 方法中，战略家决策（stride=2 机制）：

```python
# 战略家决策（stride=2，代码信号强制触发）
strategy = None
if ctx.strategist and (round_num == 1 or round_num % 2 == 0 or self._should_force_strategy(ctx)):
    strategy = self._strategist_decide(ctx, round_num)
```

**触发条件：**
1. 第一轮总是触发
2. 每两轮触发一次（偶数轮）
3. 代码级强制触发条件（`_should_force_strategy()`）：
   - 维度轮次接近上限
   - 连续低覆盖
   - 新颖度分数持续走低
   - 记录员判断需要升级

### 3.4 决策流程

`_strategist_decide()` 方法：
1. 注入当前维度 ID（由 SessionController 的 DimensionState 驱动）
2. 构建战略家上下文（复用 scribe 的 token 预算）
3. 调用 `decide_strategy()`（V1）或 `decide_strategy_v2()`（V2，议程图驱动）
4. 处理论程图更新（V2）
5. 验证策略输出（质量门）
6. 去重主持人通知
7. 持久化到 transcript

## 4. 交互接口

### 4.1 与 SessionController 的交互

- **维度状态同步**：SessionController 的 `DimensionState` 决定当前维度，战略家通过 `set_current_dimension()` 接收
- **议程图驱动**（V2）：战略家接收 `AgendaGraph` 状态，输出 `agenda_updates` 操作议程图
- **质量门验证**：`session_ctrl.validate_strategy(strategy)` 交叉检查锚点回应质量
- **健康度信号消费**：战略家的输出影响 SessionController 的状态决策

### 4.2 与主持人（Moderator）的交互

战略家通过 `moderator_notice` 字段向主持人传递场控通知：

```python
# salon.py 中注入战略家通知到主持人
if ctx.last_strategy and ctx.last_strategy.moderator_notice:
    strategist_notice = f"【战略家通知】{ctx.last_strategy.moderator_notice}"
    signal_injection = f"{signal_injection}\n\n{strategist_notice}" if signal_injection else strategist_notice
```

主持人只做传递，不做内容判断。

### 4.3 与参与者（Participants）的交互

战略家通过两种方式影响参与者：

1. **锚定问题注入**：当前讨论问题写入 `current_focus` 白板，所有参与者可见
2. **策略注入**（`_build_strategy_injection()`）：
   - V1：注入 `cot_template`（强制思考模板）
   - V2：注入 `current_question`、`discussion_intent`、`thinking_hints`（条件性提示）
3. **选人建议**：`preferred_agents` 字段建议最适合发言的参与者（软引导）

### 4.4 与记录员（Scribe）的交互

- **输入**：接收记录员的 `RoundAnalysis`（本轮分析）和 `AnchorCoverageCheck`（锚点回应检查）
- **输出**：战略家的锚定问题传递给记录员用于下一轮分析

### 4.5 与议程图（AgendaGraph）的交互（V2）

战略家可以输出 `agenda_updates`，包含四种操作：
- `add`：添加新问题节点
- `park`：搁置问题
- `merge`：合并问题
- `unpark`：取消搁置

这些更新受 SessionController 审批。

## 5. 配置方式

战略家本身没有独立的 YAML 配置文件，其行为通过以下方式定义：

1. **角色约束**（`config/roles/strategist_role.md`）：定义战略家的职能边界和行为准则
2. **灵魂系统**：战略家使用 `BaseAgent` 的灵魂系统，通过 `soul_path` 参数加载配置
3. **策略 YAML 文件**（`config/souls/sulaodi/strategies/*.yaml`）：这些是参与者的策略配置，不是战略家的配置。战略家通过 prompt 注入这些策略信息来指导参与者

## 6. 版本差异

### 6.1 V1（维度地图驱动）

- 输出 `StrategyOutput`，包含 `anchor_question`、`cot_template`、`moderator_notice`
- 使用强制思考模板（`cot_template`）注入参与者思考过程

### 6.2 V2（议程图驱动）

- 输出 `StrategyOutputV2`，包含 `current_question`、`discussion_intent`、`thinking_hints`、`agenda_updates`
- 移除强制模板，改为条件性思考提示
- 支持动态议程图更新

## 7. 设计约束

### 7.1 行为约束

- **不发言**：不参与讨论内容
- **不选人**：只提建议，最终选人由战术调度层决定
- **不发通知**：主持人通知只做传递
- **不评判观点对错**：只关注维度覆盖率，不关注论证质量
- **维度管理**：防止讨论过早收敛到单一维度，确保覆盖所有核心维度

### 7.2 决策质量保障

1. **节奏感知**：根据讨论进度（前段/中段/后段）调整策略
2. **覆盖率修正**：根据实际维度覆盖比例调整节奏提示
3. **拔高信号**：当讨论过度聚焦细节时，要求提炼抽象原则
4. **通知去重**：避免重复发送相同场控通知
5. **质量门验证**：SessionController 交叉检查锚点回应质量

### 7.3 状态管理

战略家维护内部状态：
- `_roadmap`：讨论路线图（开局生成，不变）
- `_last_anchor_question`：上一轮锚定问题（用于去重和评估）
- `_last_dimension_id`：当前维度 ID（由 SessionController 注入）

战略家本身不决定维度切换，而是由 SessionController 的 `DimensionState` 驱动，战略家只为当前维度生成引导性内容。

## 8. 相关文件

### 8.1 核心实现文件

- `src/agents/strategist.py` - 战略家 Agent 的主要实现
- `config/roles/strategist_role.md` - 战略家职能约束定义

### 8.2 使用战略家的系统文件

- `src/core/modes/salon.py` - 沙龙模式策略，包含战略家的完整生命周期管理
- `src/core/modes/base.py` - 模式基类，定义 ModeContext 包含 strategist 字段

### 8.3 相关文档

- `docs/strategist-upgrade.md` - 战略家升级计划（反坍缩与反滥调）
- `docs/implementation-plan.md` - 实现计划中关于战略家的部分
- `docs/specification.md` - 系统规范中关于战略家的定义

## 9. 设计理念

战略家的设计体现了"过程即输出"的核心哲学：

1. **维度守护**：确保讨论覆盖所有核心维度，防止过早收敛
2. **有机引导**：通过锚定问题引导讨论，而非强制控制
3. **松耦合协作**：与主持人、参与者、记录员等组件保持松耦合
4. **质量保障**：通过多层验证机制确保策略输出质量

战略家是多智能体对话系统中的关键协调组件，通过维度管理确保讨论的全面性和深度，同时保持与其他组件的松耦合协作。