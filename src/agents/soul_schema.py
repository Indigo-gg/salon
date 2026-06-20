"""Soul 微模块 Pydantic Schema

定义 YAML 策略文件的数据结构。每个策略文件（如 dissent.yaml）对应一个 StrategyModule，
包含可选的认知工具箱、语气调节和目标层级。

设计原则：
- YAML 骨架用 Pydantic 严格校验（id、condition、trigger 等字段）
- instruction 等文本内容用 str 类型，允许写作者用自然语言
- 所有字段都有合理的默认值，降低策划的写作门槛
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CognitiveTool(BaseModel):
    """认知工具——策略文件中的一个可选思维工具。"""

    id: str = Field(
        description="工具唯一标识，如 'deconstruct_binary'。同策略文件内不可重复。"
    )
    condition: str = Field(
        description="何时使用此工具。用于日志和调试，不参与自动选择。"
    )
    instruction: str = Field(
        description="具体做法，内嵌散文。直接注入 prompt。"
    )
    intent_trigger: list[str] = Field(
        default_factory=list,
        description="关联的 rhetorical_intent 值。匹配时优先选择此工具。"
        "可选值：deconstruct, invite, ground, bridge, unsettle, crystallize"
    )
    position_trigger: list[str] = Field(
        default_factory=list,
        description="关联的 dialogue_position 值。匹配时选择此工具。"
        "可选值：first, named, follow, rejoin"
    )


class Tone(BaseModel):
    """语气调节——策略文件中的一个语气变体。"""

    id: str = Field(
        description="语气唯一标识，如 'calm_down'。同策略文件内不可重复。"
    )
    trigger_energy: str | None = Field(
        default=None,
        description="触发此语气的能量状态。可选值：high, medium, low"
    )
    trigger_position: str | None = Field(
        default=None,
        description="触发此语气的对话位置。可选值：first, named, follow, rejoin"
    )
    instruction: str = Field(
        description="语气调节指令，内嵌散文。直接注入 prompt。"
    )


class Goals(BaseModel):
    """目标层级——策略的首要目标和禁忌。"""

    primary: str = Field(
        description="首要目标，一句话。"
    )
    taboo: str = Field(
        description="禁忌事项，可以是多句话。"
    )


class Posture(BaseModel):
    """姿态——发言的切入棱镜，独立于策略的选择维度。"""

    id: str = Field(
        description="姿态唯一标识，如 'concept_surgery'。文件名（不含 .yaml）。"
    )
    name: str = Field(
        description="姿态的中文名称，如 '概念手术'。"
    )
    summary: str = Field(
        description="一句话概述这个姿态的切入角度。用于 Phase 1 的策略目录展示。"
    )
    instruction: str = Field(
        description="具体做法，内嵌散文。注入 Phase 2 的 prompt 中。"
    )


class StrategyModule(BaseModel):
    """策略模块——一个 YAML 策略文件的完整结构。"""

    preamble: str = Field(
        description="策略概述，在所有工具之前注入。描述这个发言类型的总体指导。"
    )
    tools: list[CognitiveTool] = Field(
        default_factory=list,
        description="可选的认知工具箱。运行时按 rhetorical_intent + dialogue_position 选择 1-2 个。"
    )
    tones: list[Tone] = Field(
        default_factory=list,
        description="可选的语气变体。运行时按 energy + dialogue_position 选择 1 个。"
    )
    goals: Goals = Field(
        description="目标层级：首要目标 + 禁忌。"
    )
