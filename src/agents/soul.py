from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from src.agents.soul_schema import CognitiveTool, Posture, StrategyModule, Tone
from src.llm.common_prompts import INTENT_MODIFIER_MAP

logger = logging.getLogger(__name__)

# 通用标签集合，用于判断 Soul 标题中哪个 group 是名字
_GENERIC_LABELS = {"核心身份", "参与者", "视角", "观察者", "哲学家"}


def parse_soul_title(core_text: str) -> tuple[str, str]:
    """从 core.md 的标题中提取 (role, name)。

    兼容两种格式：
    - 旧格式: # 参与者 — 苏老迪  → role="参与者", name="苏老迪"
    - 新格式: # 苏老迪 — 核心身份  → role="核心身份", name="苏老迪"
    - 新格式: # 安妮 — 观念的拓扑学家  → role="观念的拓扑学家", name="安妮"
    """
    title_match = re.search(r"^#\s+(.+?)(?:\s*[—–-]\s*(.+))?$", core_text, re.MULTILINE)
    raw_g1 = title_match.group(1).strip() if title_match else "participant"
    raw_g2 = title_match.group(2).strip() if title_match and title_match.group(2) else ""

    # 判断哪个 group 是名字（短），哪个是角色描述（长）
    # 新格式: group1=名字(2-4字), group2=描述(>4字)
    # 旧格式: group1=角色(>4字), group2=名字(2-4字)
    if raw_g2 in _GENERIC_LABELS or raw_g2.endswith("视角"):
        # group 2 是通用标签 → group 1 是名字
        return raw_g2 or "participant", raw_g1
    if raw_g2 and len(raw_g1) <= 4 and len(raw_g2) > 4:
        # group 1 短（名字），group 2 长（描述）→ 新格式
        return raw_g2, raw_g1
    if raw_g1 and len(raw_g2) <= 4 and len(raw_g1) > 4:
        # group 1 长（角色），group 2 短（名字）→ 旧格式
        return raw_g1, raw_g2 or raw_g1
    # 默认: group 1 = role, group 2 = name
    return raw_g1, raw_g2 or raw_g1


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
    role_archetype: str = "analyst"  # synthesizer / analyst / provocateur / pragmatist
    # v2 分层加载字段
    core_text: str = ""                          # Layer 0: 核心身份文本
    strategy_modules: dict[str, StrategyModule] = field(default_factory=dict)  # Layer 1: YAML 微模块
    modifiers: dict[str, str] = field(default_factory=dict)    # Layer 2: 场景修饰
    postures: dict[str, Posture] = field(default_factory=dict) # 姿态库（独立维度）
    is_layered: bool = False                     # 是否使用分层格式
    strategy_aliases: dict[str, str] = field(default_factory=dict)  # 策略别名映射
    arc_postures: dict[str, list[dict]] = field(default_factory=dict)  # 叙事弧线姿态 {"opening": [{"speech_type": "Dissent", "hint": "..."}], ...}
    # GMARA: 角色类型（用于查找 role_constraints 配置）
    # 可选值: builder / skeptic / observer / moderator / 留空（无约束）
    role_type: str = ""

    def get_full_prompt(self) -> str:
        """Return the combined prompt: persona + role constraints."""
        if self.role_prompt:
            return self.raw_text + "\n\n---\n\n" + self.role_prompt
        return self.raw_text

    def get_postures_summary(self) -> str:
        """生成姿态库摘要，用于 Phase 1 的 RouteDecision prompt。

        格式：每行一个姿态的 id + 名称 + 一句话概述。
        """
        if not self.postures:
            return ""
        lines = []
        for p in self.postures.values():
            lines.append(f"- {p.id}（{p.name}）：{p.summary}")
        return "\n".join(lines)

    def get_posture_instruction(self, posture_id: str) -> str:
        """根据姿态 ID 返回完整指令文本，用于 Phase 2 prompt 注入。"""
        posture = self.postures.get(posture_id)
        return posture.instruction.strip() if posture else ""

    def get_strategy_catalog(self) -> str:
        """生成策略目录摘要，用于 Phase 1 的 RouteDecision prompt。

        每个策略一行：名称 + preamble 的第一句话。
        """
        if not self.strategy_modules:
            return ""
        lines = []
        for key, module in self.strategy_modules.items():
            # 取 preamble 的第一句作为摘要
            first_sentence = module.preamble.strip().split("。")[0].split("\n")[0]
            if not first_sentence.endswith("。"):
                first_sentence += "。"
            lines.append(f"- {key}: {first_sentence}")
        return "\n".join(lines)

    def get_arc_postures_text(self, phase: str) -> str:
        """获取指定弧线阶段的姿态建议文本，用于参与者 prompt 注入。

        Args:
            phase: 弧线阶段（"opening" / "contention" / "closing"）
        """
        postures = self.arc_postures.get(phase, [])
        if not postures:
            return ""
        hints = [f"{p['speech_type']}: {p['hint']}" for p in postures]
        return f"建议动作：{' / '.join(hints)}。"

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

        # Layer 1: 按 speech_type 加载 YAML 微模块
        if speech_type:
            strategy_key = speech_type.lower()
            # 策略别名解析：如果请求的策略不存在，检查别名映射
            if strategy_key not in self.strategy_modules and strategy_key in self.strategy_aliases:
                strategy_key = self.strategy_aliases[strategy_key]
            if strategy_key in self.strategy_modules:
                module = self.strategy_modules[strategy_key]
                parts.append(self._build_module_prompt(
                    module, dialogue_position, energy, rhetorical_intent,
                ))

        # Layer 2: 按场景上下文 + discussion_intent 加载修饰
        if scene_context or discussion_intent:
            for modifier_key, modifier_text in self.modifiers.items():
                if self._should_load_modifier(modifier_key, scene_context or "", discussion_intent or ""):
                    parts.append(f"\n\n## 场景调节\n\n{modifier_text}")

        # 缝合型角色例外：Extend 类型时放宽单靶点约束
        if self.role_archetype == "synthesizer" and speech_type and speech_type.lower() == "extend":
            parts.append("\n\n## 缝合例外\n"
                         "你的核心动作是连接多人观点。你可以同时回应多个靶点，"
                         "但必须收敛为一个结论，而不是把所有人的观点再复述一遍。")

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

        # Glue instruction 已移至 build_speak_prompt() 的末尾注入，
        # 确保它作为最终防线覆盖所有上层步骤指令。
        # 不再在 soul 模块内部注入，避免被后续指令覆盖。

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
        """加载分层 Soul。path 必须是包含 core.md 的目录。"""
        p = Path(path)
        if not p.is_dir():
            raise FileNotFoundError(
                f"[Soul] Soul 路径必须是目录，不是文件: {path}。"
                f"请使用分层目录格式（core.md + strategies/ + modifiers/）。"
            )
        return cls._load_layered(str(p))

    @classmethod
    def _load_layered(cls, soul_dir: str) -> Soul:
        """加载分层 Soul 目录。

        目录结构：
        soul_dir/
        ├── core.md              # Layer 0: 核心身份
        ├── strategies/          # Layer 1: 认知策略（仅 .yaml）
        │   ├── thesis.yaml
        │   ├── dissent.yaml
        │   └── ...
        └── modifiers/           # Layer 2: 场景修饰
            ├── abstract.md
            └── ...
        """
        core_path = Path(soul_dir) / "core.md"
        if not core_path.exists():
            raise FileNotFoundError(f"[Soul] 目录 {soul_dir} 缺少 core.md")

        core_text = core_path.read_text(encoding="utf-8")

        # 解析核心身份的基本信息
        role, name = parse_soul_title(core_text)

        sections = cls._parse_sections(core_text)

        # 加载 YAML 策略模块
        strategy_modules: dict[str, StrategyModule] = {}
        strategies_dir = Path(soul_dir) / "strategies"
        if strategies_dir.is_dir():
            for f in sorted(strategies_dir.glob("*.yaml")):
                try:
                    raw = yaml.safe_load(f.read_text(encoding="utf-8"))
                    if raw is None:
                        logger.warning(f"[Soul] YAML 策略 {f} 为空，跳过")
                        continue
                    strategy_modules[f.stem] = StrategyModule(**raw)
                except Exception as e:
                    logger.error(f"[Soul] YAML 策略 {f} 解析失败: {e}")
                    raise

        # 加载修饰模块（.md 格式）
        modifiers: dict[str, str] = {}
        modifiers_dir = Path(soul_dir) / "modifiers"
        if modifiers_dir.is_dir():
            for f in sorted(modifiers_dir.glob("*.md")):
                modifiers[f.stem] = f.read_text(encoding="utf-8").strip()

        # 加载姿态库（YAML 格式）
        postures: dict[str, Posture] = {}
        postures_dir = Path(soul_dir) / "postures"
        if postures_dir.is_dir():
            for f in sorted(postures_dir.glob("*.yaml")):
                try:
                    raw = yaml.safe_load(f.read_text(encoding="utf-8"))
                    if raw is None:
                        logger.warning(f"[Soul] 姿态文件 {f} 为空，跳过")
                        continue
                    postures[f.stem] = Posture(**raw)
                except Exception as e:
                    logger.error(f"[Soul] 姿态文件 {f} 解析失败: {e}")
                    raise

        # 加载策略别名映射（可选）
        strategy_aliases: dict[str, str] = {}
        aliases_path = Path(soul_dir) / "strategy_aliases.yaml"
        if aliases_path.exists():
            try:
                raw_aliases = yaml.safe_load(aliases_path.read_text(encoding="utf-8"))
                if isinstance(raw_aliases, dict) and "aliases" in raw_aliases:
                    strategy_aliases = raw_aliases["aliases"]
                    logger.info(f"[Soul] {name} 加载策略别名: {strategy_aliases}")
            except Exception as e:
                logger.warning(f"[Soul] {name} 策略别名加载失败: {e}")

        # 加载叙事弧线姿态（可选）
        arc_postures: dict[str, list[dict]] = {}
        arc_postures_path = Path(soul_dir) / "arc_postures.yaml"
        if arc_postures_path.exists():
            try:
                raw_arc = yaml.safe_load(arc_postures_path.read_text(encoding="utf-8"))
                if isinstance(raw_arc, dict):
                    arc_postures = raw_arc
                    logger.info(f"[Soul] {name} 加载叙事弧线姿态: {list(arc_postures.keys())}")
            except Exception as e:
                logger.warning(f"[Soul] {name} 叙事弧线姿态加载失败: {e}")

        logger.info(
            f"[Soul] 分层加载 {name}: "
            f"core={len(core_text)} chars, "
            f"{len(strategy_modules)} strategies, "
            f"{len(modifiers)} modifiers, "
            f"{len(postures)} postures, "
            f"arc_postures={list(arc_postures.keys())}"
        )

        # 启动时校验：检查推荐策略文件是否齐全
        recommended_strategies = {"thesis", "dissent", "extend", "ask", "new_angle", "concede"}
        available = set(strategy_modules.keys())
        missing = recommended_strategies - available
        if missing:
            logger.warning(
                f"[Soul] {name} 缺少推荐策略文件: {missing}。"
                f"如果战略家指派这些策略，角色将 fallback 到纯 core_text。"
            )

        # 解析角色原型
        role_archetype = sections.get("角色原型", sections.get("Role Archetype", "analyst")).strip().lower()
        _archetype_map = {"缝合型": "synthesizer", "分析型": "analyst", "挑衅型": "provocateur", "实用型": "pragmatist"}
        role_archetype = _archetype_map.get(role_archetype, role_archetype)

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
            role_archetype=role_archetype,
            core_text=core_text,
            strategy_modules=strategy_modules,
            modifiers=modifiers,
            postures=postures,
            is_layered=True,
            strategy_aliases=strategy_aliases,
            arc_postures=arc_postures,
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

