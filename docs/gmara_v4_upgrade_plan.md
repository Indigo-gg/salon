# GMARA 架构升级与《逻辑推演 V4》适配实施方案

本文档旨在梳理系统升级到 GMARA 架构的具体实施路径。我们将针对《逻辑推演 V4》的核心精神，修复此前方案在机制失真和代码融合上的盲点。本方案通俗平实，直接对标当前系统代码现状。

---

## 一、 核心问题修复与机制纠偏（回应《逻辑推演 V4》要求）

### 1. 引入 Claim Validator 的确定性校验（解决反身性悖论）
**问题回顾**：大模型结构化输出 JSON 表示“我要反驳 Claim A”，但其实际生成的文本可能完全脱离了 Claim A。如果不加校验，就会导致图谱错乱，系统陷入“反身性悖论”。
**解决方案**：
* 在接收到大模型的 `SpeechOutput` 之后，不能无条件相信其声明的 `target_claim`。
* 必须在系统代码中增加一个 **`ClaimValidator`**，在将反驳主张写入图谱前进行语义一致性校验。
* **技术选型建议**：推荐使用轻量级的 Embedding 相似度计算（如本地跑一个小型的 sentence-transformers 模型）。计算大模型生成的 `speech` 与原目标 `Claim A` 的语义关联度，如果低于阈值，则判定这是一次“无效的偏题反驳”。

### 2. 落实“中性事实注入”原则（防止打破第四面墙）
**问题回顾**：直接向大模型注入警告指令（如：“你违规了，你已经 2 轮未回应 Claim X”），会导致 Agent 放弃角色扮演，变成复读系统规则的机器。
**解决方案**：
* 在 `src/core/injection_router.py` 的 `InjectionRouter` 中新增名为 `neutral_fact_unanswered_claims` 的 `InjectionRule`。
* 规则生成的文本必须是完全**中立的事实陈述**。例如：`“事实更新：Claim X 提出后，已历经 2 轮讨论，目前尚未收到针对性回应。”`
* 这些文本将作为“骨架信息”混入参与者的 `round_info` 中，作为对话地形的一部分，让 Agent 像人类辩手发现漏洞一样，自行决定是否利用这个事实。

### 3. 柔性认识论标记（防止硬拦截导致幻觉）
**问题回顾**：如果在验证新主张的认识论层级（epistemic layer）和证据时，发现证据不足就直接拦截报错，会逼迫大模型凭空捏造虚假数据。
**解决方案**：
* 依赖检查和证据验证必须是**非阻断性（柔性）的**。
* 如果 Agent 提出的新观点无法提供具体证据，图谱控制器会照单全收，但在图谱节点上为其打上系统级的 **`[Unverified]`（未验证）标签**。
* 这个带标签的节点会被图谱广播给其他 Agent，尤其是扮演 Skeptic（质疑者）的角色。把证伪和淘汰“无根主张”的权力交还给大模型间的相互博弈。

### 4. 细化 `new_claims` 的结构化颗粒度
**问题回顾**：原方案用 `list[str]` 返回新主张，导致提取到的只有纯文本，后续还需要额外花 Token 去解析其认识论层级和支撑证据。
**解决方案**：
* 废弃原方案的 `list[str]` 结构，在 `SpeechOutput` 的 Schema 中定义嵌套的 **`NewClaimDetail`** 模型。
* `NewClaimDetail` 必须包含：
  - `content` (str): 主张内容本身。
  - `epistemic_layer` (str): 认识论层级（例如 empirical/logical/normative）。
  - `evidence` (str | None): 可选的支撑证据。
* 这样一次 LLM 请求就能拿到构建图谱节点所需的全部关键属性。

---

## 二、 代码融合方案（适配当前项目现状）

### 1. 解决现有的两阶段生成与 SpeechOutput 改造冲突
**现状盲点**：系统在 `src/agents/base.py` 中是两阶段生成的：阶段 1 的 `_plan_speech` 决定意图路线（如 Extend/Thesis），阶段 2 的 `speak` 生成具体内容。如果阶段 2 的 JSON 中 `ClaimOperation` 自行变为了 `rebuttal`，将发生逻辑撕裂。
**融合策略**：
* **硬性约束注入**：在调用阶段 2 `speak` 时，不仅将阶段 1 生成的 `RouteDecision.speech_type` 作为文本 prompt 传入，还要在传递给大模型的 JSON Schema（`SpeechOutput`）中做动态限制。
* 在构建阶段 2 的 `messages` 时，明确声明：“你当前的角色动作已被强制指定为 `{speech_type}`，你的所有新主张和图谱操作必须服务于该目标”。通过强制对齐两阶段状态，杜绝意图冲突。

### 2. 核心路由与维度管理层的深度挂载
**现状盲点**：完全脱离了 `injection_router.py` 和 `session_controller.py` 等核心引擎。
**融合策略**：
* **信号路由 (`injection_router.py`)**：新增的警告（如前文提到的中性事实注入、图谱偏离警告）不再散落在外部，全部封装为继承自 `InjectionRule` 的对象，注册到 `InjectionRouter._default_rules()` 中统一调度，与现有的 `circuit_breaker`、`density_alert` 享受相同的优先权判定。
* **认知终止开关 (`session_controller.py`)**：当图谱推演触发“死胡同”判定（例如某分支的基础假设已被公认证伪，无继续讨论的必要），将该信号传递给 `SessionController`。不自行进行硬切断，而是调用现有的 `self.dimension.switch_to_next(round_num)`，触发平滑的议题或维度切换，保障现有叙事弧线（Narrative Arc）和生命周期管理不受破坏。

### 3. 动态角色约束挂载点
**现状盲点**：不应在系统早期写死全局的 `ROLE_CONSTRAINTS` 字典。
**融合策略**：
* 将角色倾向（例如 Skeptic 更容易触发 Challenge 操作）与现有的 `Soul` 对象结构结合。
* 利用现有的 `soul.get_strategy_catalog()` 或在 `soul_schema.py` 中拓展角色的操作偏好权重，通过阶段 1 的 `build_plan_prompt` 动态传入。
* 这样 Moderators 就可以通过修改单个 Agent 的 Soul 配置来调节整场推演的风格，而无需改动核心骨架代码。

---

## 三、 时间估算与实施排期

| 阶段 | 预计时间 | 核心任务 |
|---|---|---|
| **阶段零：图谱引擎增强** | 1-2 天 | 实现 `ClaimValidator`（语义比对），升级 `NewClaimDetail` 结构化对象，实现 `[Unverified]` 柔性打标逻辑。 |
| **阶段一：生成管线对齐** | 1-2 天 | 改造 `src/agents/base.py`，实现两阶段生成的意图强绑定；下放动态角色约束到 `Soul`。 |
| **阶段二：中性事实注入路由** | 1-2 天 | 编写并注册 `injection_router.py` 新规则，测试未响应 Claim 的自然提示效果。 |
| **阶段三：终止开关接入** | 1 天 | 打通图谱状态机与 `session_controller.py`，实现依据图谱逻辑状态平滑触发 `switch_to_next()`。 |
| **总计** | 4-7 天 | 完整覆盖《逻辑推演 V4》的修正版 GMARA 升级落地。 |
