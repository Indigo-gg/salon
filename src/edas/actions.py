"""ActionSpace — 动作空间管理器。

定义一个模式中 Agent 可以做的所有事情。
对外只暴露一个入口：get_available()。

设计要点（来自 review 修正）：
- Precondition 和 Rule 统一为 ActionConstraint
- ActionSpace 不再强制注入 idle 兜底（由 Runtime 处理 system_error）
- params_schema 支持动态生成（Callable[[ModeState], dict]）
"""
from __future__ import annotations

from typing import Any, Callable

from edas.types import (
    ActionConstraint,
    ActionDef,
    ConstraintKind,
    ModeState,
    PreconditionRegistry,
    estimate_tokens,
)


class ActionSpace:
    """动作空间管理器。

    对外只暴露一个入口：get_available()。
    内部自动串联所有 ActionConstraint，调用者不需要区分 Precondition 和 Rule。
    """

    def __init__(
        self,
        actions: list[ActionDef],
        constraints: list[ActionConstraint] | None = None,
    ) -> None:
        self.actions = actions
        self.constraints = constraints or []

    def get_available(self, agent_id: str, state: ModeState) -> list[ActionDef]:
        """唯一入口。返回当前 agent 可执行的合法动作列表。

        内部串联：
        1. 检查每个动作的 preconditions（通过 PreconditionRegistry）
        2. 检查每个 ActionConstraint 是否 block 该动作
        3. 不再强制注入 idle 兜底（Runtime 层处理无合法动作的情况）
        """
        available = []
        for action in self.actions:
            if self._is_available(action, agent_id, state):
                available.append(action)
        return available

    def _is_available(self, action: ActionDef, agent_id: str, state: ModeState) -> bool:
        """检查动作是否可用。"""
        # 1. Precondition 检查（通过注册表）
        ok, _ = action.check_preconditions(agent_id, state, PreconditionRegistry)
        if not ok:
            return False

        # 2. ActionConstraint 检查（统一接口）
        for constraint in self.constraints:
            ok, _ = constraint.check(action, agent_id, state)
            if not ok:
                return False

        return True

    def to_llm_schema(
        self,
        available: list[ActionDef],
        state: ModeState | None = None,
    ) -> dict[str, Any]:
        """将合法动作列表转换为 Function Calling 的 JSON Schema。

        LLM 只能在这个 schema 内选择，从根源上杜绝非法动作。

        Args:
            available: 合法动作列表
            state: 当前状态（用于动态 params_schema 生成）
        """
        functions = []
        for action in available:
            # 支持动态 schema（Callable[[ModeState], dict]）
            if callable(action.params_schema) and state is not None:
                schema = action.params_schema(state)
            elif callable(action.params_schema):
                schema = {}  # 无 state 时用空 schema
            else:
                schema = action.params_schema

            functions.append({
                "name": action.type,
                "description": action.description,
                "parameters": schema,
            })

        return {
            "type": "function",
            "function": {
                "name": "select_action",
                "description": "从可用动作中选择一个执行",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [a.type for a in available],
                            "description": "选择的动作类型",
                        },
                        "params": {
                            "oneOf": [
                                {"$ref": f"#/$defs/{a.type}"}
                                for a in available
                            ],
                        },
                    },
                    "required": ["action"],
                    "$defs": {
                        a.type: (
                            callable(a.params_schema) and state is not None
                            and a.params_schema(state)
                            or (callable(a.params_schema) and {} or a.params_schema)
                        )
                        for a in available
                    },
                },
            },
            "available_actions": functions,
        }
