from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.agents.soul_schema import CognitiveTool, StrategyModule, Tone
from src.llm.common_prompts import GLUE_INSTRUCTION_TEMPLATE, INTENT_MODIFIER_MAP

logger = logging.getLogger(__name__)


@dataclass
class Soul:
    name: str
    role: str
    basic_profile: str
    personality_traits: str
    self_perception: str
    behavioral_principles: str
    raw_text: str
    role_prompt: str = ""
    speech_style: str = ""
    core_thesis: str = ""
    # v2 分层加载字段
    core_text: str = ""                          # Layer 0: 核心身份文本
    strategies: dict[str, str] = field(default_factory=dict)   # Layer 1: 旧格式策略（.md 原文）
    strategy_modules: dict[str, StrategyModule] = field(default_factory=dict)  # Layer 1: YAML 微模块
    modifiers: dict[str, str] = field(default_factory=dict)    # Layer 2: 场景修饰
    is_layered: bool = False                     # 是否使用分层格式

    def get_full_prompt(self) -> str:
        """Return the combined prompt: persona + role constraints."""
        if self.role_prompt:
            return self.raw_text + "\n\n---\n\n" + self.role_prompt
        return self.raw_text

    def build_prompt(
        self,
        speech_type: str | None = None,
        scene_context: str | None = None,
        discussion_intent: str | None = None,
        dialogue_position: str | None = None,
        energy: str | None = None,
        rhetorical_intent: str | None = None,
    ) -> str:
        """根据当前情境构建分层 prompt。

        Args:
            speech_type: 当前发言类型，用于选择 Layer 1 策略
            scene_context: 当前场景上下文（参与者自判断），用于选择 Layer 2 修饰
            discussion_intent: 讨论意图（来自战略家），用于 Layer 2 的默认映射
            dialogue_position: 对话位置（first/named/follow/rejoin），用于微模块选择
            energy: 能量状态（high/medium/low），用于语气选择
            rhetorical_intent: 修辞意图，用于工具选择

        Returns:
            分层拼接后的 prompt 文本。非分层模式下返回 raw_text。
        """
        if not self.is_layered:
            return self.raw_text

        parts = [self.core_text]

        # Layer 1: 按 speech_type 加载认知策略
        if speech_type:
            strategy_key = speech_type.lower()

            # 优先使用 YAML 微模块
            if strategy_key in self.strategy_modules:
                module = self.strategy_modules[strategy_key]
                parts.append(self._build_module_prompt(
                    module, dialogue_position, energy, rhetorical_intent,
                ))
            # 回退到旧格式 .md
            elif strategy_key in self.strategies:
                parts.append(f"\n\n## 当前认知策略\n\n{self.strategies[strategy_key]}")

        # Layer 2: 按场景上下文 + discussion_intent 加载修饰
        if scene_context or discussion_intent:
            for modifier_key, modifier_text in self.modifiers.items():
                if self._should_load_modifier(modifier_key, scene_context or "", discussion_intent or ""):
                    parts.append(f"\n\n## 场景调节\n\n{modifier_text}")

        return "\n".join(parts)

    def _build_module_prompt(
        self,
        module: StrategyModule,
        dialogue_position: str | None,
        energy: str | None,
        rhetorical_intent: str | None,
    ) -> str:
        """将 YAML 策略模块按微模块选择逻辑拼装为 prompt 文本。"""
        sections = [f"\n\n## 当前认知策略\n\n{module.preamble.strip()}"]

        # 选择 1-2 个认知工具
        selected_tools = self._select_tools(module.tools, rhetorical_intent, dialogue_position)
        if selected_tools:
            tool_lines = []
            for tool in selected_tools:
                tool_lines.append(f"**当前适用的思维方式：{tool.condition}**")
                tool_lines.append(tool.instruction.strip())
            sections.append("\n".join(tool_lines))

        # 选择 1 个语气
        selected_tone = self._select_tone(module.tones, energy, dialogue_position)
        if selected_tone:
            sections.append(f"**语气调节：**\n{selected_tone.instruction.strip()}")

        # 目标和禁忌
        sections.append(f"**本轮目标：** {module.goals.primary.strip()}")
        sections.append(f"**禁忌：** {module.goals.taboo.strip()}")

        # Glue instruction
        sections.append(GLUE_INSTRUCTION_TEMPLATE.format(role_name=self.name).strip())

        return "\n\n".join(sections)

    @staticmethod
    def _select_tools(
        tools: list[CognitiveTool],
        rhetorical_intent: str | None,
        dialogue_position: str | None,
    ) -> list[CognitiveTool]:
        """从工具箱中选择 1-2 个最相关的认知工具。

        选择优先级：
        1. intent_trigger 匹配 rhetorical_intent
        2. position_trigger 匹配 dialogue_position
        3. fallback 到第一个工具
        """
        if not tools:
            return []

        scored: list[tuple[int, CognitiveTool]] = []
        for tool in tools:
            score = 0
            if rhetorical_intent and rhetorical_intent in tool.intent_trigger:
                score += 10
            if dialogue_position and dialogue_position in tool.position_trigger:
                score += 5
            scored.append((score, tool))

        # 按分数降序排列
        scored.sort(key=lambda x: x[0], reverse=True)

        # 选择最高分的 1-2 个（分数 > 0 优先，否则取第一个）
        selected = []
        for score, tool in scored:
            if score > 0 or not selected:
                selected.append(tool)
            if len(selected) >= 2:
                break

        return selected

    @staticmethod
    def _select_tone(
        tones: list[Tone],
        energy: str | None,
        dialogue_position: str | None,
    ) -> Tone | None:
        """从语气变体中选择 1 个最匹配的。

        选择优先级：
        1. trigger_energy 匹配 energy
        2. trigger_position 匹配 dialogue_position
        3. fallback 到第一个（无 trigger 条件的默认语气）
        """
        if not tones:
            return None

        # 精确匹配
        for tone in tones:
            if energy and tone.trigger_energy == energy:
                return tone
            if dialogue_position and tone.trigger_position == dialogue_position:
                return tone

        # fallback：返回无 trigger 条件的默认语气
        for tone in tones:
            if not tone.trigger_energy and not tone.trigger_position:
                return tone

        # 最终 fallback：返回第一个
        return tones[0]

    @staticmethod
    def _should_load_modifier(key: str, scene_context: str, discussion_intent: str) -> bool:
        """判断是否应该加载某个场景修饰。

        加载策略：基于 discussion_intent 的规则映射 + scene_context 补充判断。
        映射定义在 src/llm/common_prompts.INTENT_MODIFIER_MAP 中。
        """
        # scene_context 是参与者在 intent 阶段自判断的结果
        scene_modifiers = [s.strip() for s in scene_context.split(",")] if scene_context else []

        # 1. 如果 scene_context 明确指定了当前场景，直接匹配
        if key in scene_modifiers:
            return True

        # 2. 基于 discussion_intent 的默认映射
        default_modifiers = INTENT_MODIFIER_MAP.get(discussion_intent, [])
        return key in default_modifiers

    def inject_role(self, role_prompt_text: str) -> None:
        """Inject role-specific constraints into this soul."""
        self.role_prompt = role_prompt_text

    @classmethod
    def load(cls, path: str) -> Soul:
        """自动检测格式并加载 Soul。

        如果 path 是目录，使用分层加载；如果是文件，使用传统全量加载。
        """
        p = Path(path)
        if p.is_dir():
            return cls._load_layered(str(p))
        return cls._load_legacy(str(p))

    @classmethod
    def _load_layered(cls, soul_dir: str) -> Soul:
        """加载分层 Soul 目录。

        目录结构：
        soul_dir/
        ├── core.md              # Layer 0: 核心身份
        ├── strategies/          # Layer 1: 认知策略（.yaml 优先，.md 回退）
        │   ├── thesis.yaml
        │   ├── dissent.yaml
        │   └── ...
        └── modifiers/           # Layer 2: 场景修饰
            ├── abstract.md
            └── ...
        """
        core_path = Path(soul_dir) / "core.md"
        if not core_path.exists():
            logger.warning(f"[Soul] 目录 {soul_dir} 缺少 core.md，回退到全量加载")
            md_files = list(Path(soul_dir).glob("*.md"))
            if md_files:
                return cls._load_legacy(str(md_files[0]))
            raise FileNotFoundError(f"No soul files found in {soul_dir}")

        core_text = core_path.read_text(encoding="utf-8")

        # 解析核心身份的基本信息
        title_match = re.search(r"^#\s+(.+?)(?:\s*[—–-]\s*(.+))?$", core_text, re.MULTILINE)
        role = title_match.group(1).strip() if title_match else "participant"
        name = title_match.group(2).strip() if title_match and title_match.group(2) else role

        sections = cls._parse_sections(core_text)

        # 加载策略模块：优先 .yaml，回退 .md
        strategies: dict[str, str] = {}
        strategy_modules: dict[str, StrategyModule] = {}
        strategies_dir = Path(soul_dir) / "strategies"
        if strategies_dir.is_dir():
            # 先收集所有 yaml 和 md 文件
            yaml_files = {f.stem: f for f in strategies_dir.glob("*.yaml")}
            md_files = {f.stem: f for f in strategies_dir.glob("*.md")}

            # 优先加载 yaml
            for stem, f in sorted(yaml_files.items()):
                try:
                    raw = yaml.safe_load(f.read_text(encoding="utf-8"))
                    strategy_modules[stem] = StrategyModule(**raw)
                    logger.debug(f"[Soul] 加载 YAML 策略: {stem}")
                except Exception as e:
                    logger.warning(f"[Soul] YAML 策略 {f} 解析失败: {e}，尝试回退 .md")
                    if stem in md_files:
                        strategies[stem] = md_files[stem].read_text(encoding="utf-8").strip()

            # 加载没有对应 .yaml 的 .md 文件
            for stem, f in sorted(md_files.items()):
                if stem not in strategy_modules and stem not in strategies:
                    strategies[stem] = f.read_text(encoding="utf-8").strip()

        # 加载修饰模块（保持 .md 格式）
        modifiers: dict[str, str] = {}
        modifiers_dir = Path(soul_dir) / "modifiers"
        if modifiers_dir.is_dir():
            for f in sorted(modifiers_dir.glob("*.md")):
                modifier_name = f.stem
                modifiers[modifier_name] = f.read_text(encoding="utf-8").strip()

        logger.info(
            f"[Soul] 分层加载 {name}: "
            f"core={len(core_text)} chars, "
            f"{len(strategy_modules)} yaml strategies, "
            f"{len(strategies)} md strategies, "
            f"{len(modifiers)} modifiers"
        )

        return cls(
            name=name,
            role=role,
            basic_profile=sections.get("你是谁", sections.get("基本画像", "")),
            personality_traits=sections.get("你的内核", sections.get("性格特质", "")),
            self_perception=sections.get("你的矛盾", sections.get("自我认知", "")),
            behavioral_principles=sections.get("你怎么想", sections.get("行为准则", "")),
            speech_style=sections.get("你怎么说话", sections.get("Speech Style", "")),
            raw_text=core_text,
            core_thesis=sections.get("核心主张", sections.get("Core Thesis", "")),
            core_text=core_text,
            strategies=strategies,
            strategy_modules=strategy_modules,
            modifiers=modifiers,
            is_layered=True,
        )

    @classmethod
    def _load_legacy(cls, path: str) -> Soul:
        """传统全量加载（单个 .md 文件）。"""
        text = Path(path).read_text(encoding="utf-8")

        # Parse the title: # Role — Name
        title_match = re.search(r"^#\s+(.+?)(?:\s*[—–-]\s*(.+))?$", text, re.MULTILINE)
        role = title_match.group(1).strip() if title_match else "participant"
        name = title_match.group(2).strip() if title_match and title_match.group(2) else role

        sections = cls._parse_sections(text)

        return cls(
            name=name,
            role=role,
            basic_profile=sections.get("你是谁", sections.get("基本画像", sections.get("Basic Profile", ""))),
            personality_traits=sections.get("你的内核", sections.get("性格特质", sections.get("Personality Traits", ""))),
            self_perception=sections.get("你的矛盾", sections.get("自我认知", sections.get("Self-Perception", ""))),
            behavioral_principles=sections.get("你怎么想", sections.get("行为准则", sections.get("Behavioral Principles", ""))),
            speech_style=sections.get("你怎么说话", sections.get("Speech Style", "")),
            raw_text=text,
            core_thesis=sections.get("核心主张", sections.get("Core Thesis", "")),
        )

    @staticmethod
    def _parse_sections(text: str) -> dict[str, str]:
        """解析 markdown 中的 ## 标题段落。"""
        sections: dict[str, str] = {}
        current_section = ""
        current_content: list[str] = []

        for line in text.split("\n"):
            header_match = re.match(r"^##\s+(.+)", line)
            if header_match:
                if current_section:
                    sections[current_section] = "\n".join(current_content).strip()
                current_section = header_match.group(1).strip()
                current_content = []
            else:
                current_content.append(line)

        if current_section:
            sections[current_section] = "\n".join(current_content).strip()

        return sections

