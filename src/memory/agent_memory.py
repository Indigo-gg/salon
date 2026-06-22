"""每个 Agent 的论证栈（Argument Stack）——动态叙事结构。

与旧版 AgentMemory 的区别：
- 旧版：回溯性碎片记录（"我说过什么"）
- 新版：前瞻性叙事结构（"我的论证走到哪了，下一步去哪"）

字段来源：
- core_thesis: Soul 文件静态定义
- current_focus: 主持人 speaker_focus 每轮更新
- established: speaker_focus 历史累积
- unresolved_challenges: 结构化摘要中提取（目标=我 且 类型=Dissent）
- understood_claims: agent 每轮发言时对他人论点的理解记录（直白语言）
- next_direction: agent 自己每轮发言后输出
- used_arguments: 白板 active_concepts × 历史发言，动态计算（不存储）
- position_map: 角色在每个问题上的立场追踪（v2 新增）
- argument_inventory: 论证库存，追踪论证是否被挑战（v2 新增）
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


# 条目上限
MAX_ESTABLISHED = 5
MAX_CHALLENGES = 5
MAX_CLAIMS = 5

# 条目字数上限
FOCUS_MAX_CHARS = 80
CHALLENGE_MAX_CHARS = 80
CLAIM_MAX_CHARS = 100


def _truncate(text: str, max_chars: int) -> str:
    """截取文本到指定长度。"""
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


# ---------------------------------------------------------------------------
# 立场图谱（Position Map）—— v2 新增
# ---------------------------------------------------------------------------

@dataclass
class StanceEntry:
    """一个立场条目。"""
    question_id: str           # 关联的问题节点 ID
    stance: str                # 立场描述（角色自声明）
    confidence: str = "tentative"  # strong / tentative / conflicted
    evolved_from: str | None = None  # 如果立场变化了，记录前一个立场
    round_expressed: int = 0   # 表达该立场的轮次


class PositionMap:
    """立场图谱——追踪角色在每个问题上的立场。"""

    def __init__(self):
        self.stances: dict[str, StanceEntry] = {}  # question_id -> StanceEntry

    def update(
        self,
        question_id: str,
        stance: str,
        confidence: str = "tentative",
        round_num: int = 0,
    ) -> None:
        """角色自声明立场更新（从 SpeechOutput.stance_update 提取）。"""
        if question_id in self.stances:
            old = self.stances[question_id]
            if old.stance != stance:
                self.stances[question_id] = StanceEntry(
                    question_id=question_id,
                    stance=stance,
                    confidence=confidence,
                    evolved_from=old.stance,
                    round_expressed=round_num,
                )
        else:
            self.stances[question_id] = StanceEntry(
                question_id=question_id,
                stance=stance,
                confidence=confidence,
                round_expressed=round_num,
            )

    def get_relevant_stances(self, question_ids: list[str]) -> list[StanceEntry]:
        """获取与当前问题相关的已有立场。"""
        return [
            self.stances[qid]
            for qid in question_ids
            if qid in self.stances
        ]

    def to_prompt_text(self, question_ids: list[str]) -> str:
        """生成注入 prompt 的立场文本。"""
        entries = self.get_relevant_stances(question_ids)
        if not entries:
            return ""
        parts = ["【你的已有立场】"]
        for e in entries:
            line = f"- 在「{e.question_id}」上：{e.stance}"
            if e.evolved_from:
                line += f"（从「{e.evolved_from}」演变而来）"
            parts.append(line)
        return "\n".join(parts)


# ---------------------------------------------------------------------------
# 论证库存（Argument Inventory）—— v2 新增
# ---------------------------------------------------------------------------

@dataclass
class ArgumentEntry:
    """一个论证条目。"""
    question_id: str
    argument: str                # 论证摘要
    argument_type: str           # thesis / rebuttal / evidence / analogy
    round_expressed: int
    was_challenged: bool = False
    challenger: str | None = None
    challenge_round: int | None = None
    challenge_resolved: bool = False


class ArgumentInventory:
    """论证库存——追踪角色用过哪些论证，以及是否被挑战。"""

    MAX_ARGUMENTS = 10

    def __init__(self):
        self.arguments: list[ArgumentEntry] = []

    def add(self, entry: ArgumentEntry) -> None:
        self.arguments.append(entry)
        if len(self.arguments) > self.MAX_ARGUMENTS:
            self.arguments = self.arguments[-self.MAX_ARGUMENTS:]

    def mark_challenged(
        self,
        challenger: str,
        target_claim: str,
        round_num: int,
    ) -> None:
        """标记论证被挑战。基于 Dissent 类型的 target_claim 字段匹配。

        target_claim 由 LLM 在 Dissent 发言中填写，格式如 "惠子: 创造力需要自由意志"。
        匹配策略（三级降级）：
        1. 精确子串匹配：claim_text 是 entry.argument 的子串
        2. 关键词交集匹配：至少 2 个关键词重叠
        3. 降级到最近一个未被挑战的论证（最后手段）
        """
        # 提取论点部分（去掉 "发言者名: " 前缀）
        claim_text = target_claim.split(": ", 1)[-1] if ": " in target_claim else target_claim

        # 策略1：精确子串匹配
        for entry in reversed(self.arguments):
            if not entry.was_challenged and claim_text in entry.argument:
                entry.was_challenged = True
                entry.challenger = challenger
                entry.challenge_round = round_num
                return

        # 策略2：关键词交集匹配
        claim_words = set(claim_text.replace("，", " ").replace("。", " ").replace("、", " ").split())
        best_match = None
        best_overlap = 0
        for entry in reversed(self.arguments):
            if entry.was_challenged:
                continue
            arg_words = set(entry.argument.replace("，", " ").replace("。", " ").replace("、", " ").split())
            overlap = len(claim_words & arg_words)
            if overlap > best_overlap:
                best_overlap = overlap
                best_match = entry
        if best_match and best_overlap >= 2:
            best_match.was_challenged = True
            best_match.challenger = challenger
            best_match.challenge_round = round_num
            return

        # 策略3：降级到最近一个未被挑战的论证
        for entry in reversed(self.arguments):
            if not entry.was_challenged:
                entry.was_challenged = True
                entry.challenger = challenger
                entry.challenge_round = round_num
                return

    def get_unresolved_challenges(self, limit: int = 2) -> list[ArgumentEntry]:
        """获取未回应的挑战。"""
        unresolved = [
            e for e in self.arguments
            if e.was_challenged and not e.challenge_resolved
        ]
        return unresolved[-limit:]

    def to_prompt_text(self, limit: int = 2) -> str:
        """生成注入 prompt 的挑战文本。"""
        challenges = self.get_unresolved_challenges(limit)
        if not challenges:
            return ""
        parts = ["【未回应的质疑】"]
        for c in challenges:
            parts.append(f"- {c.challenger}在第{c.challenge_round}轮质疑了你的论点：{c.argument}")
        return "\n".join(parts)


@dataclass
class ArgumentStack:
    """每个 agent 的论证栈——动态叙事结构。

    设计原则：
    - core_thesis 来自 Soul，静态不变
    - current_focus 由主持人 speaker_focus 更新
    - established 从 speaker_focus 历史累积
    - unresolved_challenges 从结构化摘要中规则提取
    - understood_claims 由 agent 每轮发言时输出，记录对他人论点的直白理解
    - next_direction 由 agent 自己输出
    - used_arguments 动态计算，不存储
    """
    agent_id: str

    # 核心主张（来自 Soul 文件，整场讨论不变）
    core_thesis: str = ""

    # 当前论证焦点（每轮由主持人 speaker_focus 更新）
    current_focus: str = ""

    # 已建立的支点（从 speaker_focus 历史累积）
    established: list[str] = field(default_factory=list)

    # 未回应的挑战（别人对我的反驳，从结构化摘要中提取）
    unresolved_challenges: list[str] = field(default_factory=list)

    # 对他人论点的理解记录（每轮发言后更新，用直白语言概括）
    understood_claims: list[str] = field(default_factory=list)

    # 下一步方向（agent 自己每轮发言后输出的一句话）
    next_direction: str = ""

    # 立场图谱（v2 新增）——追踪角色在每个问题上的立场
    position_map: PositionMap = field(default_factory=PositionMap)

    # 论证库存（v2 新增）——追踪论证是否被挑战
    argument_inventory: ArgumentInventory = field(default_factory=ArgumentInventory)

    def save_to_file(self, path: str) -> None:
        """将论证栈保存为 JSON 文件。"""
        import json
        from pathlib import Path as _Path
        data = {
            "agent_id": self.agent_id,
            "core_thesis": self.core_thesis,
            "current_focus": self.current_focus,
            "established": self.established,
            "unresolved_challenges": self.unresolved_challenges,
            "understood_claims": self.understood_claims,
            "next_direction": self.next_direction,
            "position_map": {
                qid: {
                    "question_id": e.question_id,
                    "stance": e.stance,
                    "confidence": e.confidence,
                    "evolved_from": e.evolved_from,
                    "round_expressed": e.round_expressed,
                }
                for qid, e in self.position_map.stances.items()
            },
            "argument_inventory": [
                {
                    "question_id": e.question_id,
                    "argument": e.argument,
                    "argument_type": e.argument_type,
                    "round_expressed": e.round_expressed,
                    "was_challenged": e.was_challenged,
                    "challenger": e.challenger,
                    "challenge_round": e.challenge_round,
                    "challenge_resolved": e.challenge_resolved,
                }
                for e in self.argument_inventory.arguments
            ],
        }
        p = _Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load_from_file(cls, path: str) -> ArgumentStack | None:
        """从 JSON 文件加载论证栈。返回 None 如果文件不存在或解析失败。"""
        import json
        from pathlib import Path as _Path
        p = _Path(path)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            stack = cls(agent_id=data["agent_id"])
            stack.core_thesis = data.get("core_thesis", "")
            stack.current_focus = data.get("current_focus", "")
            stack.established = data.get("established", [])
            stack.unresolved_challenges = data.get("unresolved_challenges", [])
            stack.understood_claims = data.get("understood_claims", [])
            stack.next_direction = data.get("next_direction", "")
            # 恢复立场图谱
            for qid, entry in data.get("position_map", {}).items():
                stack.position_map.stances[qid] = StanceEntry(
                    question_id=entry["question_id"],
                    stance=entry["stance"],
                    confidence=entry.get("confidence", "tentative"),
                    evolved_from=entry.get("evolved_from"),
                    round_expressed=entry.get("round_expressed", 0),
                )
            # 恢复论证库存
            for entry in data.get("argument_inventory", []):
                stack.argument_inventory.arguments.append(ArgumentEntry(
                    question_id=entry["question_id"],
                    argument=entry["argument"],
                    argument_type=entry["argument_type"],
                    round_expressed=entry["round_expressed"],
                    was_challenged=entry.get("was_challenged", False),
                    challenger=entry.get("challenger"),
                    challenge_round=entry.get("challenge_round"),
                    challenge_resolved=entry.get("challenge_resolved", False),
                ))
            return stack
        except Exception as e:
            logger.warning(f"[ArgumentStack] Failed to load from {path}: {e}")
            return None

    def update_from_round(
        self,
        speaker_focus: str = "",
        challenges: list[str] | None = None,
        next_dir: str = "",
        claims: list[str] | None = None,
    ) -> None:
        """每轮结束后更新论证栈。"""
        if speaker_focus:
            self.current_focus = _truncate(speaker_focus, FOCUS_MAX_CHARS)
            # 避免重复添加相同的支点
            if self.current_focus not in self.established:
                self.established.append(self.current_focus)
                if len(self.established) > MAX_ESTABLISHED:
                    self.established = self.established[-MAX_ESTABLISHED:]
        if challenges:
            for c in challenges:
                truncated = _truncate(c, CHALLENGE_MAX_CHARS)
                if truncated and truncated not in self.unresolved_challenges:
                    self.unresolved_challenges.append(truncated)
            if len(self.unresolved_challenges) > MAX_CHALLENGES:
                self.unresolved_challenges = self.unresolved_challenges[-MAX_CHALLENGES:]
        if claims:
            for c in claims:
                truncated = _truncate(c, CLAIM_MAX_CHARS)
                if truncated and truncated not in self.understood_claims:
                    self.understood_claims.append(truncated)
            if len(self.understood_claims) > MAX_CLAIMS:
                self.understood_claims = self.understood_claims[-MAX_CLAIMS:]
        if next_dir:
            self.next_direction = next_dir

    def resolve_challenge(self, challenge_text: str) -> None:
        """标记某个挑战已被回应，从未解决列表中移除。"""
        self.unresolved_challenges = [
            c for c in self.unresolved_challenges
            if challenge_text not in c and c not in challenge_text
        ]

    def to_prompt_text(
        self,
        used_arguments: list[str] | None = None,
        relevant_question_ids: list[str] | None = None,
    ) -> str:
        """生成注入 prompt 的论证栈文本。如果全部为空则返回空字符串。

        Args:
            used_arguments: 已使用的论据列表（动态计算）
            relevant_question_ids: 与当前问题相关的节点 ID，用于注入立场图谱
        """
        parts = []

        if self.core_thesis:
            parts.append(f"核心主张：{self.core_thesis}")

        if self.current_focus:
            parts.append(f"当前焦点：{self.current_focus}")

        if self.established:
            items = "\n".join(f"- {s}" for s in self.established)
            parts.append(f"已建立的支点：\n{items}")

        if self.unresolved_challenges:
            items = "\n".join(f"- {c}" for c in self.unresolved_challenges)
            parts.append(f"未回应的挑战：\n{items}")

        if self.understood_claims:
            items = "\n".join(f"- {c}" for c in self.understood_claims)
            parts.append(f"你对他人论点的理解：\n{items}")

        if used_arguments:
            items = "、".join(used_arguments)
            parts.append(f"你已用过的论据：{items}")

        if self.next_direction:
            parts.append(f"你上次说想推进的方向：{self.next_direction}")

        # v2 新增：立场图谱注入
        if relevant_question_ids:
            stance_text = self.position_map.to_prompt_text(relevant_question_ids)
            if stance_text:
                parts.append(stance_text)

        # v2 新增：未回应挑战注入
        challenge_text = self.argument_inventory.to_prompt_text(limit=2)
        if challenge_text:
            parts.append(challenge_text)

        if not parts:
            return ""

        text = "\n\n".join(parts)
        text += "\n\n⚠️ 请不要重复已使用的论据。如果有未回应的挑战，优先处理。"
        return text


# 保留旧名称的别名，便于渐进迁移
AgentMemory = ArgumentStack
