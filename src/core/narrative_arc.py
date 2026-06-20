"""叙事弧线——维度内的"破题→交锋→收束"节奏控制。

核心设计：
- 每个维度（Stage）有自己的叙事弧线，不绑定全局进度
- 分离时钟：时间信号（dim_round_count）只喂给战略家，参与者听 discussion_intent
- 语义相变：已有的 speech_type 在不同阶段获得不同语义
- 非对称分发：每个参与者收到的建议动作因其 Soul 而异

用法：
    from src.core.narrative_arc import (
        compute_arc_thresholds, INTENT_TO_PHASE, ArcDeviationTracker,
        build_phase_hint, build_phase_reflection,
    )
"""

from __future__ import annotations

import logging
from enum import Enum

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 弧线阶段枚举
# ---------------------------------------------------------------------------

class ArcPhase(str, Enum):
    """叙事弧线的三个阶段。"""
    OPENING = "opening"          # 破题：用直觉/经历划定阵营
    CONTENTION = "contention"    # 展开/交锋：针对具体分歧正面碰撞
    CLOSING = "closing"          # 收束：明确残留分歧，各方最终立场陈述


# ---------------------------------------------------------------------------
# Intent → Phase 硬映射
# ---------------------------------------------------------------------------

INTENT_TO_PHASE: dict[str, ArcPhase] = {
    "establish": ArcPhase.OPENING,
    "explore": ArcPhase.OPENING,
    "contend": ArcPhase.CONTENTION,
    "deepen": ArcPhase.CONTENTION,
    "synthesize": ArcPhase.CLOSING,
}


# ---------------------------------------------------------------------------
# 动态阈值计算
# ---------------------------------------------------------------------------

def compute_arc_thresholds(max_dim_rounds: int) -> tuple[int, int]:
    """根据维度最大轮次计算弧线阶段阈值。

    Returns:
        (opening_threshold, contention_threshold)
        - dim_round_count < opening_threshold → 破题
        - opening_threshold <= dim_round_count < contention_threshold → 展开/交锋
        - dim_round_count >= contention_threshold → 深化/收束
    """
    opening = max(1, round(max_dim_rounds * 0.30))
    contention = max(opening + 1, round(max_dim_rounds * 0.75))
    return opening, contention


# ---------------------------------------------------------------------------
# Phase hint 生成（给战略家的时间信号）
# ---------------------------------------------------------------------------

def build_phase_hint(
    dim_round_count: int,
    opening_threshold: int,
    contention_threshold: int,
) -> str:
    """生成战略家的 phase_hint 文本（软约束）。"""
    if dim_round_count < opening_threshold:
        return (
            f"破题阶段（第 {dim_round_count} 轮，阈值 <{opening_threshold}）。"
            "参与者还没有建立立场。"
            "你的 current_question 应该指向一个具体的、有争议空间的问题。"
            "建议 discussion_intent 为 establish 或 explore。"
        )
    elif dim_round_count < contention_threshold:
        return (
            f"展开/交锋阶段（第 {dim_round_count} 轮，阈值 "
            f"{opening_threshold}-{contention_threshold - 1}）。"
            "参与者已亮明立场，核心矛盾已暴露。"
            "针对具体分歧制造碰撞，追问立场之间的矛盾。"
            "建议 discussion_intent 为 contend 或 deepen。"
        )
    else:
        return (
            f"深化/收束阶段（第 {dim_round_count} 轮，阈值 >={contention_threshold}）。"
            "如果多轮交锋后无新观点，"
            "考虑通过 agenda_updates 推进到新维度。"
            "建议 discussion_intent 为 synthesize。"
        )


# ---------------------------------------------------------------------------
# 偏离计数器
# ---------------------------------------------------------------------------

class ArcDeviationTracker:
    """追踪战略家对叙事弧线建议的偏离。

    设计原则：审计而非干预——不强制覆盖，但让偏离可见。
    """

    def __init__(self, warning_threshold: int = 2):
        self.deviation_count: int = 0
        self.warning_threshold: int = warning_threshold

    def check(
        self,
        strategy_intent: str,
        arc_recommended_intent: str,
    ) -> None:
        """检查战略家的 intent 是否偏离弧线建议。"""
        if strategy_intent != arc_recommended_intent:
            self.deviation_count += 1
        else:
            self.deviation_count = 0

    def get_warning(self) -> str:
        """如果连续偏离超过阈值，返回警告文本。"""
        if self.deviation_count >= self.warning_threshold:
            return (
                f"\n⚠️ 你已经连续 {self.deviation_count} 轮偏离叙事弧线建议。"
                f"如果这是有意的，请在 moderator_notice 中说明原因。"
                f"如果不是，请调整 discussion_intent。"
            )
        return ""


# ---------------------------------------------------------------------------
# 语义相变 + 非对称分发（给参与者的 prompt）
# ---------------------------------------------------------------------------

def _get_arc_phase(discussion_intent: str) -> ArcPhase:
    """从 discussion_intent 推断弧线阶段。未知 intent 回退到 CONTENTION 并记日志。"""
    phase = INTENT_TO_PHASE.get(discussion_intent)
    if phase is None:
        logger.warning(
            f"[NarrativeArc] 未知的 discussion_intent: '{discussion_intent}'，"
            f"回退到 contention 阶段。已知 intent: {list(INTENT_TO_PHASE.keys())}"
        )
        return ArcPhase.CONTENTION
    return phase


def build_phase_reflection(
    discussion_intent: str,
    is_first_speaker_in_dim: bool,
    arc_postures: dict[str, list[dict]] | None = None,
) -> str:
    """根据战略家的 intent 和角色 Soul 构建阶段感知 prompt。

    这个输出将注入到参与者的 system prompt 中（通过 DISCUSSION_BEHAVIOR_RULES 占位符）。

    Args:
        discussion_intent: 战略家本轮的 discussion_intent
        is_first_speaker_in_dim: 当前发言者是否是本维度的第一位发言者
        arc_postures: 从 Soul 的 arc_postures.yaml 加载的姿态建议
            格式: {"opening": [{"speech_type": "Dissent", "hint": "..."}], ...}
    """
    phase = _get_arc_phase(discussion_intent)

    # 从 Soul 姿态获取建议
    suggested = (arc_postures or {}).get(phase.value, [])
    suggestion_text = ""
    if suggested:
        hints = [f"{s['speech_type']}: {s['hint']}" for s in suggested]
        suggestion_text = f"\n建议动作：{' / '.join(hints)}。"

    if phase == ArcPhase.OPENING:
        if is_first_speaker_in_dim:
            return (
                f"【当前情景】：新议题刚抛出，画布空白，尚未有人表态。"
                f"请不要进行学术论证。"
                f"\n【合法动作的特殊含义】："
                f"\n- Thesis：用你的第一直觉或生活经验划定阵营，给出靶子。"
                f"\n- Dissent：质疑这个问题本身的有效性或隐藏的偏见。"
                f"\n- Ask：用一个反常识的问题试探其他人的底线。"
                f"\n- Pass：你确实没有想说的。"
                f"{suggestion_text}"
            )
        else:
            return (
                f"【当前情景】：破冰者已亮明立场，各方阵营尚未成型。"
                f"\n【合法动作的特殊含义】："
                f"\n- Thesis：用你的视角划定自己的阵营（不是附和前者）。"
                f"\n- Dissent：用一句话指出你与前者直觉上的根本冲突。"
                f"\n- Extend：用另一个意想不到的角度为前者补充弹药（不是重复他的话）。"
                f"\n- Ask：用反问试探，暂不暴露底牌。"
                f"{suggestion_text}"
            )

    elif phase == ArcPhase.CONTENTION:
        return (
            f"【当前情景】：讨论已进入交锋期，阵营清晰，核心矛盾已暴露。不需要再铺垫。"
            f"\n【合法动作的特殊含义】："
            f"\n- Dissent：精准攻击对方推论中的致命漏洞（如代价、极端场景、逻辑断裂）。"
            f"\n- Extend：在他人论点上推进新一步，或综合多方观点。"
            f"\n- Concede：承认对方论点的合理性，但划定你的底线。"
            f"\n- New_Angle：引入尚未被考虑的视角（慎用——不要逃避交锋）。"
            f"{suggestion_text}"
        )

    else:  # closing
        return (
            f"【当前情景】：本维度时间即将耗尽。不要再开启新的战场或纠缠于细枝末节。"
            f"\n【合法动作的特殊含义】："
            f"\n- Thesis：给出一锤定音的结论，概括你的最终立场。"
            f"\n- Concede：坦白承认你与某人存在永远无法弥合的分歧，并说明为什么这种分歧是有价值的。"
            f"\n- Extend：寻找刚才激烈交锋中大家不自觉达成一致的底层逻辑。"
            f"{suggestion_text}"
        )
