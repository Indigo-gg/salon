"""维度状态机——代码控制维度生命周期。

DimensionState 是维度切换的唯一权威数据源。
不依赖 LLM 判断 should_switch，而是基于代码信号（轮次、覆盖率、新颖度）驱动。

支持非线性导航：跳过已自然覆盖的维度，回溯覆盖不足的维度。

用法：
    from src.core.dimension_state import DimensionState

    dim_state = DimensionState(roadmap, config)
    dim_state.advance_round(round_num)
    switch, reason = dim_state.check_switch_needed(round_num, anchor_quality, novelty, speeches_since_novel)
    if switch:
        dim_state.switch_to_next(round_num)
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.agents.strategist import DiscussionRoadmap, MandatoryDim
    from src.config import SalonConfig

logger = logging.getLogger(__name__)


class DimensionState:
    """维度状态机——代码控制维度生命周期，支持非线性导航。"""

    def __init__(self, roadmap: DiscussionRoadmap, config: SalonConfig):
        self.roadmap = roadmap
        self.dimension_sequence: list[str] = list(roadmap.dimension_sequence)
        self.current_index: int = 0
        self.dim_start_round: int = 0
        self.dim_round_count: int = 0
        self.consecutive_low_coverage: int = 0
        self.max_rounds_per_dim: int = config.discussion.max_rounds_per_dimension
        self.coverage_history: dict[str, list[str]] = {}  # dim_id -> ["quality:source", ...]
        self.previous_dimension_summary: str = ""  # 上一维度的讨论总结（维度切换过渡用）
        self.total_rounds: int = config.discussion.max_rounds  # 总轮次，用于比例阈值计算
        self._elevated_this_dim: bool = False  # 当前维度是否已触发过拔高信号
        self.has_spoken_in_current_dim: bool = False  # 当前维度是否已有非 Pass 发言（叙事弧线破冰者检测）

    @property
    def current_dimension_id(self) -> str:
        """当前维度 ID。"""
        return self.dimension_sequence[self.current_index]

    @property
    def current_dimension(self) -> MandatoryDim:
        """当前维度的完整信息。"""
        dim_id = self.current_dimension_id
        return next(d for d in self.roadmap.mandatory_dimensions if d.id == dim_id)

    def advance_round(self, round_num: int) -> None:
        """每轮开始时调用，更新维度轮次计数。"""
        self.dim_round_count = round_num - self.dim_start_round

    def check_switch_needed(
        self,
        round_num: int,
        anchor_quality: str = "unknown",
        novelty_score: float = 0.5,
        speeches_since_novel: int = 0,
        interaction_density: float = 1.0,
    ) -> tuple[bool, str]:
        """
        代码级维度切换判断。不依赖 LLM。

        信号来源：
        1. 轮次超时（硬截断）
        2. 连续低质量回应（锚点被敷衍）
        3. 连续低新颖度发言（话题枯竭，复用 SchedulingState 信号）
        4. 互动密度过低（参与者自说自话，缺乏交锋）

        Args:
            interaction_density: 上一轮的互动密度（0-1），由 reference_density
                和 stance_opposition 加权计算。默认 1.0（无数据时不干预）。

        Returns:
            (should_switch, reason)
        """
        # 规则1：轮次超时（硬截断）— 使用比例阈值
        hard_limit = max(8, round(self.total_rounds * 0.25))
        effective_hard = min(self.max_rounds_per_dim, hard_limit)
        if self.dim_round_count >= effective_hard:
            return True, f"维度已讨论 {self.dim_round_count} 轮，达到硬上限 {effective_hard}"

        # 规则2：连续低质量回应（锚点被敷衍）
        if anchor_quality in ("ignored", "token"):
            self.consecutive_low_coverage += 1
            if self.consecutive_low_coverage >= 2:
                return True, f"参与者连续 {self.consecutive_low_coverage} 轮无法实质性回应"
        else:
            self.consecutive_low_coverage = 0

        # 规则3：连续低新颖度——话题在当前维度上已枯竭
        if speeches_since_novel >= 3 and self.dim_round_count >= 2:
            return True, f"连续 {speeches_since_novel} 轮无新观点，当前维度话题枯竭"

        # 规则4：参与者已表态但缺乏交锋（互动密度过低）
        if self.dim_round_count >= 3 and interaction_density < 0.2:
            dim_quals = self.coverage_history.get(self.current_dimension_id, [])
            # 至少 2 个不同参与者通过锚点或交叉覆盖表态
            # 格式: "quality:source:agent_id" 或 "quality:source"（向后兼容）
            unique_contributors = set()
            for q in dim_quals:
                parts = q.split(":")
                if len(parts) >= 3 and parts[2]:
                    # 有 agent_id，用它去重
                    unique_contributors.add(parts[2])
                elif len(parts) >= 2:
                    # 无 agent_id，用 source 作为 fallback
                    unique_contributors.add(parts[1])
                else:
                    unique_contributors.add(q)
            if len(unique_contributors) >= 2:
                return True, (
                    f"参与者已表态但缺乏实质性交锋"
                    f"（互动密度 {interaction_density:.2f}）"
                )

        return False, ""

    def check_elevation_needed(self) -> tuple[bool, str]:
        """检查是否需要"拔高"信号——不切换维度，但从细节中提炼抽象原则。

        当维度驻留超过 soft_limit 但未达 hard_limit 时触发。
        每个维度只触发一次拔高，避免重复注入。

        Returns:
            (should_elevate, reason)
        """
        soft_limit = max(5, round(self.total_rounds * 0.15))
        if self.dim_round_count >= soft_limit and not self._elevated_this_dim:
            self._elevated_this_dim = True
            return True, (
                f"维度已驻留 {self.dim_round_count} 轮（soft_limit={soft_limit}），"
                f"请从当前细节中提炼更高层原则"
            )
        return False, ""

    def switch_to_next(self, round_num: int) -> str | None:
        """
        执行维度切换。支持非线性导航：

        优先级：
        1. 选择有 cross_pollination 记录的未覆盖维度（已预热，讨论更自然）
        2. 选择 coverage 最低的未充分覆盖维度
        3. 如果所有维度都已充分覆盖，按原始序列推进
        4. 如果所有维度都已覆盖，返回 None
        """
        uncovered = self.get_uncovered_dimensions()
        if uncovered:
            # 优先选择有 cross_pollination 记录的维度（已预热）
            warmed = []
            for dim_id in uncovered:
                quals = self.coverage_history.get(dim_id, [])
                if any("cross_pollination" in q for q in quals):
                    warmed.append(dim_id)
            next_dim = warmed[0] if warmed else uncovered[0]
            if next_dim in self.dimension_sequence:
                self.current_index = self.dimension_sequence.index(next_dim)
            logger.info(
                f"[DimensionState] 非线性切换到维度: {next_dim}"
                + ("（已预热）" if next_dim in warmed else "")
            )
        elif self.current_index + 1 < len(self.dimension_sequence):
            # 所有维度都有覆盖，按序列推进
            self.current_index += 1
            logger.info(f"[DimensionState] 线性推进到维度: {self.current_dimension_id}")
        else:
            logger.info("[DimensionState] 所有维度已覆盖，无更多维度")
            return None

        self.dim_start_round = round_num
        self.dim_round_count = 0
        self.consecutive_low_coverage = 0
        self._elevated_this_dim = False
        self.has_spoken_in_current_dim = False
        return self.current_dimension_id

    def mark_first_speech(self) -> None:
        """标记当前维度已有非 Pass 发言（由 salon.py 在第一个非 Pass 发言后调用）。"""
        self.has_spoken_in_current_dim = True

    def record_coverage(self, dim_id: str, quality: str, source: str = "direct", agent_id: str = "") -> None:
        """记录维度覆盖质量（由记录员分析结果驱动）。

        Args:
            dim_id: 维度 ID
            quality: 覆盖质量 ("deep", "surface", "ignored", "token")
            source: 覆盖来源 ("direct" = 当前维度锚点回应, "cross_pollination" = 其他维度讨论中触及)
            agent_id: 覆盖的 agent ID（用于 Rule 4 去重判断，空字符串表示未知）
        """
        if dim_id not in self.coverage_history:
            self.coverage_history[dim_id] = []
        # 格式: "quality:source:agent_id"（agent_id 可选，向后兼容 "quality:source" 格式）
        entry = f"{quality}:{source}:{agent_id}" if agent_id else f"{quality}:{source}"
        self.coverage_history[dim_id].append(entry)

    def _parse_quality(self, entry: str) -> str:
        """解析 "quality:source[:agent_id]" 格式，返回有效质量值。

        cross_pollination 不算充分覆盖——它只表示讨论中偶然触及了该维度，
        不代表该维度已被作为核心焦点深入讨论。
        """
        parts = entry.split(":")
        quality = parts[0]
        source = parts[1] if len(parts) > 1 else "direct"
        if source == "cross_pollination":
            return "cross_pollination"  # 不算覆盖，只算预热
        return quality

    def get_uncovered_dimensions(self) -> list[str]:
        """获取未充分覆盖的维度列表。

        只有 direct 来源的 "deep"/"surface" 才算覆盖。
        cross_pollination（偶然触及）不算覆盖。
        """
        uncovered = []
        for dim_id in self.dimension_sequence:
            qualities = self.coverage_history.get(dim_id, [])
            if not qualities:
                uncovered.append(dim_id)
                continue
            # 只看最近 2 条记录，判断是否有实质性覆盖
            effective = [self._parse_quality(q) for q in qualities[-2:]]
            has_real_coverage = any(q in ("deep", "surface") for q in effective)
            if not has_real_coverage:
                uncovered.append(dim_id)
        return uncovered

    def is_current_covered(self) -> bool:
        """当前维度是否已充分覆盖。"""
        dim_id = self.current_dimension_id
        qualities = self.coverage_history.get(dim_id, [])
        return bool(qualities) and any(
            self._parse_quality(q) in ("deep", "surface") for q in qualities[-2:]
        )

    def get_pacing_info(self) -> dict:
        """获取维度进度信息（用于日志和 prompt 注入）。"""
        # 清理 coverage_history 格式，只暴露 quality 值
        clean_history = {}
        for dim_id, entries in self.coverage_history.items():
            clean_history[dim_id] = [self._parse_quality(e) for e in entries]
        return {
            "current_dimension_id": self.current_dimension_id,
            "current_dimension_label": self.current_dimension.label,
            "dim_round_count": self.dim_round_count,
            "max_rounds_per_dim": self.max_rounds_per_dim,
            "uncovered_count": len(self.get_uncovered_dimensions()),
            "coverage_history": clean_history,
        }
