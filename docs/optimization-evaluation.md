# 优化建议评估报告

> 评估四项优化建议的必要性、复杂度和优先级

日期：2026-06-27
状态：评估完成

---

## 一、评估总结

| 优化建议 | 必要性 | 复杂度 | 优先级 | 建议 |
|---------|--------|--------|--------|------|
| Snapshot 机制 | ❌ 已有 | 低 | - | 无需额外引入，按现有设计实现即可 |
| 并发冲突优化 | ⚠️ 中等 | 高 | P2 | 建议作为后续优化，当前保持简单 |
| 多模态上下文 | ⚠️ 中等 | 高 | P3 | 建议作为 V2 功能，先保证核心流程 |
| 异步动作支持 | ⚠️ 中等 | 很高 | P3 | 建议作为 V2 功能，需要明确 use case |

---

## 二、逐项详细评估

### 2.1 Snapshot 机制

#### 评估结论：**无需额外引入**

#### 原因分析

EDAS v2 设计中 **已经包含了 Snapshot 机制**，无需额外引入。

**现有设计**（见 `edas-v2-design.md` 第 4.1 节）：

```python
class Projection(ABC):
    def save_snapshot(self) -> dict:
        """序列化当前状态（用于 Snapshot 持久化）。默认调用 get_state().model_dump()。"""

    def load_snapshot(self, data: dict) -> None:
        """从快照恢复状态。子类可覆盖以优化反序列化。"""
```

```python
class EventStream:
    def save_snapshot(self, projection_id: str, state: dict,
                      round: int, event_id: str) -> None: ...

    def load_snapshot(self, projection_id: str) -> Snapshot | None: ...
```

**触发策略**：
- 每 20 轮自动触发一次 Snapshot
- 保存所有 Projection 的当前状态
- 恢复时从快照 + 后续事件恢复

#### 建议

**无需额外工作**，按现有设计实现即可。

---

### 2.2 并发冲突优化：从"串行队列"到"时空分片锁"

#### 评估结论：**有价值，但复杂度高，建议后续优化**

#### 问题分析

当前设计：
```
Agent A 提交动作 → 串行验证 → 写入 EventStream
Agent B 提交动作 → 串行验证 → 写入 EventStream
```

问题：
- Agent A 在客厅搜索，Agent B 在卧室说话，这两个动作不冲突
- 但当前设计会串行执行，无法并行

#### 优化方案

```python
class ActionDef:
    type: str
    description: str
    params_schema: dict
    preconditions: list[Precondition]
    resource_locks: list[str]  # 新增：资源锁声明

# 示例
ActionDef(
    type="search_room",
    description="搜索当前房间",
    resource_locks=["room:{current_room}"],  # 锁定当前房间
)

ActionDef(
    type="speak",
    description="公开发言",
    resource_locks=[],  # 无锁，可并行
)
```

#### 收益分析

| 场景 | 当前设计 | 优化后 | 收益 |
|------|---------|--------|------|
| A 搜索客厅，B 搜索卧室 | 串行执行 | 并行执行 | 速度提升 ~2x |
| A 搜索客厅，B 搜索客厅 | 串行执行 | 串行执行（同资源锁） | 无变化 |
| A 发言，B 发言 | 串行执行 | 并行执行 | 速度提升 ~2x |
| A 搜索，B 发言 | 串行执行 | 并行执行 | 速度提升 ~2x |

#### 成本分析

| 成本 | 说明 |
|------|------|
| **复杂度增加** | 需要实现锁管理器、死锁检测、超时机制 |
| **调试困难** | 并发执行增加了调试难度 |
| **状态一致性** | 需要确保 Projection 状态的一致性 |
| **测试复杂** | 需要并发测试用例 |

#### 建议

**优先级 P2**，建议作为后续优化：

1. **当前阶段**：保持串行队列，简单可靠
2. **性能瓶颈出现时**：再引入时空分片锁
3. **实现策略**：
   - 先实现无锁动作（如 speak、idle）的并行
   - 再实现资源锁动作（如 search_room）的并行

---

### 2.3 增强真正的"多模态"上下文支持

#### 评估结论：**有价值，但改动大，建议作为 V2 功能**

#### 问题分析

当前设计只支持文本：
```python
class Event:
    type: str
    payload: dict  # 只有文本字段
```

优化后支持富媒体：
```python
class MediaObject:
    type: str  # "image_url", "audio_base64"
    url: str | None
    base64: str | None
    mime_type: str

class EventPayload:
    text: str
    media: list[MediaObject]  # 新增：媒体列表
```

#### 应用场景

| 模式 | 场景 | 媒体类型 |
|------|------|---------|
| 访谈 | 受访者展示图片证据 | image |
| 剧本杀 | 搜出一段音频线索 | audio |
| 创作 | 添加场景图片 | image |
| 辩论 | 展示数据图表 | image |

#### 收益分析

| 收益 | 说明 |
|------|------|
| **场景扩展** | 支持更多交互场景 |
| **用户体验** | 更丰富的上下文信息 |
| **差异化** | 与纯文本对话系统区分 |

#### 成本分析

| 成本 | 说明 |
|------|------|
| **Event 结构改动** | 需要修改 Event 的 payload 结构 |
| **ContextAssembler 改动** | 需要支持多模态输出（OpenAI API 格式） |
| **LLM 调用改动** | 需要支持多模态输入（Vision API） |
| **存储成本** | 媒体文件需要存储（base64 或 URL） |
| **Token 成本** | 图片/音频消耗更多 token |
| **兼容性** | 不是所有 LLM 都支持多模态 |

#### 建议

**优先级 P3**，建议作为 V2 功能：

1. **当前阶段**：只支持文本，保持简单
2. **V2 阶段**：
   - 扩展 Event 结构支持媒体
   - 修改 ContextAssembler 输出 OpenAI API 格式
   - 选择支持多模态的 LLM（如 GPT-4V）
3. **实现策略**：
   - 先支持图片（最常用）
   - 再支持音频（剧本杀场景）
   - 最后支持视频（创作场景）

---

### 2.4 支持长时间运行的异步动作

#### 评估结论：**有价值，但架构改动很大，建议作为 V2 功能**

#### 问题分析

当前设计是同步执行：
```
Agent 提交动作 → 同步执行 → 返回结果 → 写入 EventStream
```

问题：
- 搜索网络、API 调用等操作可能需要几秒到几分钟
- 同步执行会阻塞整个系统

#### 优化方案

```python
# 1. Agent 输出异步动作
Action(type="search_web", params={"query": "自由意志 哲学"})

# 2. AgentRuntime 生成 TaskStartedEvent
Event(type="task_started", payload={"task_id": "t1", "action": "search_web"})

# 3. 后台 Worker 执行搜索
class AsyncTaskWorker:
    async def execute(self, task_id: str, action: Action):
        result = await self._search_web(action.params["query"])
        # 4. 完成后注入 TaskCompletedEvent
        event_stream.append(Event(
            type="task_completed",
            payload={"task_id": "t1", "result": result}
        ))

# 5. Scheduler 检测到 TaskCompletedEvent，重新提高 Agent 优先级
class GraphScheduler:
    def compute_priority(self, agents, state, projections):
        for agent_id in agents:
            # 检查是否有待处理的 TaskCompletedEvent
            if self._has_pending_task_result(agent_id, state):
                score.total += 100  # 大幅提高优先级
```

#### 应用场景

| 模式 | 场景 | 异步动作 |
|------|------|---------|
| 访谈 | 搜索受访者背景 | search_web |
| 剧本杀 | 搜索在线线索 | search_web |
| 创作 | 生成图片 | generate_image |
| 辩论 | 查询数据 | query_database |

#### 收益分析

| 收益 | 说明 |
|------|------|
| **非阻塞** | 系统不会被长时间操作阻塞 |
| **扩展性** | 支持外部 API 调用 |
| **用户体验** | 其他 Agent 可以继续发言 |

#### 成本分析

| 成本 | 说明 |
|------|------|
| **架构改动** | 需要引入任务队列、Worker、事件闭环 |
| **状态管理** | 需要跟踪任务状态（进行中、完成、失败） |
| **错误处理** | 需要处理任务失败、超时等情况 |
| **调度复杂度** | Scheduler 需要感知任务状态 |
| **调试困难** | 异步执行增加了调试难度 |
| **测试复杂** | 需要模拟异步场景 |

#### 建议

**优先级 P3**，建议作为 V2 功能：

1. **当前阶段**：只支持同步动作，保持简单
2. **V2 阶段**：
   - 引入 AsyncTaskWorker
   - 扩展 EventStream 支持 task_started/task_completed
   - 修改 Scheduler 感知任务状态
3. **实现策略**：
   - 先实现 search_web（最常用）
   - 再实现 generate_image（创作场景）
   - 最后实现 query_database（数据驱动场景）

---

## 三、优先级排序

### 3.1 当前阶段（V1）

| 优先级 | 任务 | 说明 |
|--------|------|------|
| P0 | 核心架构实现 | EventStream、Projection、ActionSpace、Scheduler |
| P0 | Salon 模式 | ClaimGraphProjection、GraphScheduler |
| P0 | 基础测试 | 单元测试、集成测试、回归测试 |
| P1 | 其他模式占位 | Interview、Debate、Creative、Murder Mystery |

### 3.2 后续阶段（V2）

| 优先级 | 任务 | 说明 |
|--------|------|------|
| P2 | 并发冲突优化 | 时空分片锁，提高并发度 |
| P3 | 多模态上下文 | 支持图片、音频 |
| P3 | 异步动作支持 | 支持长时间运行的操作 |

---

## 四、决策建议

### 4.1 Snapshot 机制

**决策**：无需额外引入，按现有设计实现。

**理由**：
- EDAS v2 设计中已包含 Snapshot 机制
- 接口已定义（`save_snapshot()`、`load_snapshot()`）
- 触发策略已明确（每 20 轮）

### 4.2 并发冲突优化

**决策**：当前阶段不实现，作为 P2 后续优化。

**理由**：
- 当前阶段串行队列足够简单可靠
- 并发优化增加复杂度，收益有限
- 等性能瓶颈出现时再优化

**触发条件**：
- 单轮执行时间 > 5 秒
- Agent 数量 > 6 个
- 用户反馈性能问题

### 4.3 多模态上下文

**决策**：当前阶段不实现，作为 P3 V2 功能。

**理由**：
- 需要修改 Event、ContextAssembler、LLM 调用等多个模块
- 依赖 LLM 的多模态能力（不是所有 LLM 都支持）
- 当前场景（哲学对话）不需要多模态

**触发条件**：
- 有明确的多模态 use case（如剧本杀音频线索）
- 选择支持多模态的 LLM（如 GPT-4V）
- 用户需求驱动

### 4.4 异步动作支持

**决策**：当前阶段不实现，作为 P3 V2 功能。

**理由**：
- 架构改动很大（任务队列、Worker、事件闭环）
- 当前场景（哲学对话）不需要异步操作
- 增加调试和测试复杂度

**触发条件**：
- 有明确的异步 use case（如搜索网络）
- 需要与外部 API 交互
- 用户需求驱动

---

## 五、总结

### 5.1 核心结论

| 优化建议 | 结论 | 理由 |
|---------|------|------|
| Snapshot 机制 | **已有，无需额外引入** | EDAS v2 设计中已包含 |
| 并发冲突优化 | **后续优化** | 当前串行足够，等性能瓶颈 |
| 多模态上下文 | **V2 功能** | 改动大，依赖 LLM 能力 |
| 异步动作支持 | **V2 功能** | 架构改动大，当前不需要 |

### 5.2 当前阶段重点

**专注于核心架构的稳定实现**：

1. EventStream + Projection 基础设施
2. ActionSpace + RuleEngine 动作系统
3. Scheduler + ContextAssembler 调度系统
4. Salon 模式端到端跑通
5. 基础测试覆盖

**避免过度设计**：

- 不要过早优化
- 不要引入不必要的复杂度
- 等需求明确后再扩展

### 5.3 未来扩展路径

```
V1（当前）                V2（未来）                V3（远期）
──────────────────────────────────────────────────────────────
核心架构                  并发优化                  分布式部署
Salon 模式                多模态支持                实时协作
基础测试                  异步动作                  插件系统
```

---

## 六、附录：优化建议详细分析

### A.1 Snapshot 机制实现成本

| 项目 | 成本 | 说明 |
|------|------|------|
| 接口定义 | 0 | 已有 |
| 实现 | 低 | 每 20 轮调用 save_snapshot() |
| 测试 | 低 | 快照保存/恢复测试 |
| 总成本 | **低** | 按现有设计实现即可 |

### A.2 并发冲突优化实现成本

| 项目 | 成本 | 说明 |
|------|------|------|
| 资源锁定义 | 低 | ActionDef 增加 resource_locks 字段 |
| 锁管理器 | 中 | 实现锁获取、释放、超时 |
| 死锁检测 | 高 | 需要实现死锁检测算法 |
| 并发执行 | 高 | 需要异步执行框架 |
| 测试 | 高 | 需要并发测试用例 |
| 总成本 | **高** | 架构改动大 |

### A.3 多模态上下文实现成本

| 项目 | 成本 | 说明 |
|------|------|------|
| Event 结构 | 低 | 增加 media 字段 |
| MediaObject | 低 | 新增数据类 |
| ContextAssembler | 中 | 支持多模态输出 |
| LLM 调用 | 中 | 支持 Vision API |
| 存储 | 中 | 媒体文件存储 |
| 测试 | 中 | 多模态测试用例 |
| 总成本 | **中** | 需要 LLM 支持 |

### A.4 异步动作实现成本

| 项目 | 成本 | 说明 |
|------|------|------|
| 任务队列 | 中 | 实现任务队列管理 |
| Worker | 中 | 实现后台 Worker |
| 事件闭环 | 高 | task_started/task_completed 事件 |
| Scheduler 改动 | 中 | 感知任务状态 |
| 错误处理 | 高 | 任务失败、超时处理 |
| 测试 | 高 | 异步场景测试 |
| 总成本 | **很高** | 架构改动很大 |
