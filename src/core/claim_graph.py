"""论点图谱（Claim Graph）——GMARA 架构的核心数据结构。

设计原则：
- ClaimGraph 是纯数据结构 + 状态查询接口
- 不持有配置引用、不做 LLM 调用
- 支持 Claim 的增删改查和状态流转
- 持久化为 JSON 文件
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from src.core.claim_types import (
    Claim,
    ClaimStatus,
    ClaimType,
    EpistemicLayer,
    GroundingTag,
    NewClaimDetail,
    QuestionStatus,
)

logger = logging.getLogger(__name__)


class ClaimGraph:
    """论点图谱——管理所有 Claim 节点及其逻辑关系。"""

    def __init__(self) -> None:
        self._claims: dict[str, Claim] = {}
        self._counter: int = 0  # 用于生成 Claim ID

    # ============================================================
    #  查询接口
    # ============================================================

    def get_by_id(self, claim_id: str) -> Optional[Claim]:
        """根据 ID 获取 Claim，不存在返回 None。"""
        return self._claims.get(claim_id)

    def get_all(self) -> list[Claim]:
        """获取所有 Claim。"""
        return list(self._claims.values())

    def get_active(self) -> list[Claim]:
        """获取所有活跃状态的 Claim。"""
        return [c for c in self._claims.values() if c.status == ClaimStatus.ACTIVE]

    def get_unchallenged(self) -> list[Claim]:
        """获取所有未被挑战的 Claim（提出后无人反驳）。"""
        return [c for c in self._claims.values() if c.status == ClaimStatus.UNCHALLENGED]

    def get_challenged(self) -> list[Claim]:
        """获取所有被挑战但尚未回应的 Claim。"""
        return [c for c in self._claims.values() if c.status == ClaimStatus.CHALLENGED]

    def get_unresponded(self, current_round: int, threshold: int = 2) -> list[Claim]:
        """获取超过 threshold 轮未被回应的活跃 Claim。"""
        result = []
        for c in self._claims.values():
            if c.status in (ClaimStatus.ACTIVE, ClaimStatus.CHALLENGED):
                rounds_since = current_round - (c.last_response_round or c.round_introduced)
                if rounds_since >= threshold:
                    result.append(c)
        return result

    def get_consensus(self) -> list[Claim]:
        """获取已达成共识的 Claim。"""
        return [c for c in self._claims.values() if c.status == ClaimStatus.CONSENSUS]

    def get_abandoned(self) -> list[Claim]:
        """获取被放弃的 Claim。"""
        return [c for c in self._claims.values() if c.status == ClaimStatus.ABANDONED]

    def get_by_author(self, author: str) -> list[Claim]:
        """获取某个 Agent 提出的所有 Claim。"""
        return [c for c in self._claims.values() if c.author == author]

    def get_children(self, claim_id: str) -> list[Claim]:
        """获取直接回应某个 Claim 的所有子 Claim。"""
        return [c for c in self._claims.values() if c.responds_to == claim_id]

    def count_by_status(self) -> dict[str, int]:
        """按状态统计 Claim 数量。"""
        counts: dict[str, int] = {}
        for c in self._claims.values():
            counts[c.status.value] = counts.get(c.status.value, 0) + 1
        return counts

    # ============================================================
    #  问题节点管理
    # ============================================================

    def get_questions(self) -> list[Claim]:
        """获取所有问题节点（type=QUESTION）。"""
        return [c for c in self._claims.values() if c.type == ClaimType.QUESTION]

    def get_active_questions(self) -> list[Claim]:
        """获取所有活跃的问题节点。"""
        return [
            c for c in self._claims.values()
            if c.type == ClaimType.QUESTION
            and c.question_status in (QuestionStatus.ACTIVE, QuestionStatus.UNEXPLORED)
        ]

    def get_claims_for_question(self, question_id: str) -> list[Claim]:
        """获取某个问题下的所有非问题 Claim。"""
        return [c for c in self._claims.values() if c.question_id == question_id and c.type != ClaimType.QUESTION]

    def get_question_coverage(self, question_id: str) -> float:
        """计算某个问题的覆盖度（0-1）。

        覆盖度 = min(1.0, total_claims / 3) * diversity_bonus
        diversity_bonus = 不同作者数 / 总参与人数（至少 2 个不同作者才算有覆盖）
        """
        claims = self.get_claims_for_question(question_id)
        if not claims:
            return 0.0
        authors = {c.author for c in claims}
        total = len(claims)
        diversity = min(1.0, len(authors) / max(len(authors), 2))
        volume = min(1.0, total / 3.0)
        # 有被挑战的 Claim 说明讨论有深度
        has_challenge = any(c.challenge_count > 0 for c in claims)
        depth_bonus = 0.1 if has_challenge else 0.0
        return min(1.0, volume * diversity + depth_bonus)

    def add_question(self, content: str, author: str, round_num: int, parent_question_id: str = "") -> str:
        """添加一个 QuestionNode。返回 Claim ID。"""
        claim = Claim(
            id="",
            author=author,
            round_introduced=round_num,
            content=content,
            type=ClaimType.QUESTION,
            question_status=QuestionStatus.UNEXPLORED,
            status=ClaimStatus.ACTIVE,
            question_id=parent_question_id,
        )
        return self.add_claim(claim)

    # ============================================================
    #  图谱驱动决策接口（GraphPolicy 消费）
    # ============================================================

    def get_focus_question(self, current_question_id: str = "") -> Claim | None:
        """返回当前最需要讨论的问题节点。

        优先级：
        1. 当前活跃问题（如果覆盖度 < 0.7）
        2. 覆盖度最低的 unexplored/active 问题
        3. None（所有问题都 well_covered）
        """
        questions = self.get_active_questions()
        if not questions:
            return None

        # 优先继续当前问题
        if current_question_id:
            current = self.get_by_id(current_question_id)
            if current and current.question_status == QuestionStatus.ACTIVE:
                coverage = self.get_question_coverage(current_question_id)
                if coverage < 0.7:
                    return current

        # 找覆盖度最低的活跃问题
        scored = []
        for q in questions:
            coverage = self.get_question_coverage(q.id)
            scored.append((coverage, q))
        scored.sort(key=lambda x: x[0])

        return scored[0][1] if scored else None

    def get_challenged_claims(self) -> list[Claim]:
        """返回所有被挑战但原作者尚未回应的 Claim（不含已被 ignore 的）。"""
        return [
            c for c in self._claims.values()
            if c.status == ClaimStatus.CHALLENGED
            and c.type != ClaimType.QUESTION
        ]

    def _has_author_response(self, claim: Claim, agent_id: str) -> bool:
        """检查 Agent 是否已直接或间接回应了一个 Claim。

        直接回应：Agent 在 claim 的直接子节点中发声。
        间接回应：Agent 反驳了挑战者（孙子节点中的捍卫行为）。
        """
        children = self.get_children(claim.id)
        # 直接回应
        for child in children:
            if child.author == agent_id and child.type != ClaimType.IGNORE:
                return True
        # 间接回应：作者反驳了挑战者
        for child in children:
            if child.type != ClaimType.REBUTTAL:
                continue
            grandchildren = self.get_children(child.id)
            for gc in grandchildren:
                if gc.author == agent_id and gc.type == ClaimType.REBUTTAL:
                    return True
        return False

    def get_unresponded_pressure(self, agent_id: str) -> list[Claim]:
        """返回某个 Agent 必须回应的 Claim 列表。

        条件：该 Agent 是 Claim 的作者，且 Claim 被挑战，且 Agent 未回应也未 ignore。
        按挑战轮次排序（最早被挑战的优先）。
        """
        result = []
        for c in self._claims.values():
            if c.author != agent_id:
                continue
            if c.status != ClaimStatus.CHALLENGED:
                continue
            if c.type == ClaimType.QUESTION:
                continue
            if not self._has_author_response(c, agent_id):
                result.append(c)

        result.sort(key=lambda c: c.round_introduced)
        return result

    def get_topology_for_agent(self, agent_id: str, max_items: int = 15) -> str:
        """为指定 Agent 生成拓扑摘要，突出其需要回应的 Claim。

        与 build_topology_summary 的区别：
        - 按问题节点组织（而非平铺）
        - 高亮当前 Agent 必须回应的 Claim
        - 包含行为警告信号
        """
        lines: list[str] = []

        # 1. 问题节点概览
        questions = self.get_questions()
        if questions:
            lines.append("【讨论问题】")
            for q in questions:
                status_label = q.question_status.value if q.question_status else "unknown"
                coverage = self.get_question_coverage(q.id)
                claims = self.get_claims_for_question(q.id)
                lines.append(f"  {q.id} [{status_label}] 覆盖度:{coverage:.0%} — {q.content} ({len(claims)}条论点)")

        # 2. 按问题分组展示 Claim
        active_claims = [
            c for c in self._claims.values()
            if c.type != ClaimType.QUESTION
            and c.status in (ClaimStatus.ACTIVE, ClaimStatus.UNCHALLENGED, ClaimStatus.CHALLENGED, ClaimStatus.CONSENSUS)
        ]
        active_claims.sort(key=lambda c: (c.question_id, c.round_introduced))

        if active_claims:
            lines.append("")
            lines.append("【论点拓扑】")
            current_qid = ""
            for claim in active_claims[:max_items]:
                if claim.question_id != current_qid:
                    current_qid = claim.question_id
                    q = self.get_by_id(current_qid)
                    q_label = q.content[:30] if q else current_qid
                    lines.append(f"  ── {q_label} ──")

                tags = [claim.status.value, claim.epistemic_layer.value]
                if claim.grounding and claim.grounding != GroundingTag.VERIFIED:
                    tags.append(f"[{claim.grounding.value}]")
                tag_str = ", ".join(tags)

                # 高亮：如果这个 Claim 需要当前 Agent 回应
                pressure_marker = ""
                if claim.author == agent_id and claim.status == ClaimStatus.CHALLENGED:
                    if not self._has_author_response(claim, agent_id):
                        pressure_marker = " [!] 你必须回应"

                lines.append(f"    Claim {claim.id} ({tag_str}): {claim.content}{pressure_marker}")

                # 子 Claim
                children = self.get_children(claim.id)
                for child in children:
                    if child.id in {c.id for c in active_claims}:
                        continue
                    child_tags = [child.status.value]
                    if child.grounding and child.grounding != GroundingTag.VERIFIED:
                        child_tags.append(f"[{child.grounding.value}]")
                    op_label = child.type.value.capitalize()
                    lines.append(f"      └─ {op_label} {child.id} ({','.join(child_tags)}): {child.content}")

        # 3. 行为警告
        warnings = self.get_behavior_warnings(agent_id)
        if warnings:
            lines.append("")
            lines.append("【待处理事项】")
            for w in warnings:
                lines.append(f"  - {w}")

        return "\n".join(lines) if lines else "（暂无论点）"

    def compute_novelty(self, recent_rounds: int = 3) -> float:
        """基于最近 N 轮新增 Claim 数量计算新颖度（0-1）。

        新颖度 = min(1.0, new_claims / expected_claims)
        expected_claims 基于参与人数估算。
        """
        if not self._claims:
            return 1.0
        max_round = max(c.round_introduced for c in self._claims.values())
        cutoff = max(0, max_round - recent_rounds)
        new_claims = [
            c for c in self._claims.values()
            if c.round_introduced > cutoff and c.type != ClaimType.QUESTION
        ]
        authors = {c.author for c in new_claims}
        expected = max(len(authors) * recent_rounds, 1)
        return min(1.0, len(new_claims) / expected)

    def should_continue(self, min_claims: int = 3, novelty_threshold: float = 0.2) -> bool:
        """基于图谱状态判断讨论是否应继续。

        终止条件（满足任一则停止）：
        1. 所有问题节点都 well_covered 或 parked
        2. 最近 N 轮新颖度持续低于阈值
        3. 没有任何活跃 Claim
        """
        # 条件 1：所有问题都已充分覆盖
        questions = self.get_active_questions()
        if not questions and self.get_questions():
            # 有问题但都不活跃 → 全部 well_covered/parked
            return False

        # 条件 2：新颖度过低
        novelty = self.compute_novelty()
        if novelty < novelty_threshold:
            # 进一步检查：是否已有足够的 Claim 总量
            total_non_question = sum(1 for c in self._claims.values() if c.type != ClaimType.QUESTION)
            if total_non_question >= min_claims:
                return False

        # 条件 3：无活跃 Claim
        active = self.get_active()
        if not active and not self.get_unchallenged():
            return False

        return True

    def get_behavior_warnings(self, agent_id: str) -> list[str]:
        """返回某个 Agent 的行为警告信号（中性事实陈述）。

        信号类型：
        - UNRESPONSIVE: 有被挑战的 Claim 多轮未回应
        - POSITION_DRIFT: 与之前表态的立场不一致（需要外部数据）
        - SEMANTIC_REPEAT: 与自己的已有 Claim 高度相似（需要 embedding）
        """
        warnings = []

        # UNRESPONSIVE: 未回应挑战
        unresponded = self.get_unresponded_pressure(agent_id)
        for claim in unresponded:
            rounds_since = 0
            # 找到最新的挑战者 Claim 的轮次
            children = self.get_children(claim.id)
            challenges = [c for c in children if c.type == ClaimType.REBUTTAL]
            if challenges:
                latest_challenge = max(challenges, key=lambda c: c.round_introduced)
                # 这里需要外部传入 current_round，暂用 survived_rounds 近似
                rounds_since = claim.survived_rounds
            warnings.append(
                f"Claim \"{claim.content[:30]}\" 被挑战后 {rounds_since} 轮未被回应"
            )

        # ABANDONED: 被自动放弃的 Claim
        abandoned = [c for c in self._claims.values() if c.author == agent_id and c.status == ClaimStatus.ABANDONED]
        for claim in abandoned:
            warnings.append(f"Claim \"{claim.content[:30]}\" 因多轮未回应挑战已被标记为放弃")

        return warnings

    # ============================================================
    #  写入接口
    # ============================================================

    def add_claim(self, claim: Claim) -> str:
        """添加一个 Claim 到图谱。返回 Claim ID。"""
        if not claim.id:
            self._counter += 1
            claim.id = f"claim_{self._counter:03d}"
        self._claims[claim.id] = claim

        # QUESTION 类型：初始化 question_status
        if claim.type == ClaimType.QUESTION and claim.question_status is None:
            claim.question_status = QuestionStatus.UNEXPLORED

        # 如果这个 Claim 回应了另一个 Claim，更新被回应者的状态
        if claim.responds_to and claim.responds_to in self._claims:
            target = self._claims[claim.responds_to]
            if claim.type == ClaimType.REBUTTAL:
                target.mark_challenged(claim.id)
            elif claim.type == ClaimType.EXTENSION:
                target.support_count += 1
                # EXTENSION 代表有人回应，UNCHALLENGED → ACTIVE
                if target.status == ClaimStatus.UNCHALLENGED:
                    target.status = ClaimStatus.ACTIVE
            elif claim.type == ClaimType.CONCESSION:
                # CONCESSION: 承认对方有理，目标 Claim 保持状态
                # 但原作者承认被驳倒 → 标记原作者的 Claim 为 CONCEDED
                pass  # CONCESSION 的目标状态不变，见下方 _handle_concession
            target.mark_responded(claim.round_introduced)

        # CONCESSION: 将发言者自己针对目标的 Claim 标记为 CONCEDED
        # 场景：Agent A 之前反驳了 Claim X，现在承认 Claim X 是对的
        # 效果：Agent A 自己的反驳 Claim → CONCEDED
        if claim.type == ClaimType.CONCESSION and claim.responds_to:
            for sibling in self.get_children(claim.responds_to):
                if sibling.author == claim.author and sibling.id != claim.id:
                    sibling.status = ClaimStatus.CONCEDED
                    logger.info("Claim %s marked CONCEDED (author %s conceded to %s)",
                                sibling.id, claim.author, claim.responds_to)

        # 如果这个 Claim 关联了一个问题，将问题标记为 ACTIVE
        if claim.question_id and claim.type != ClaimType.QUESTION:
            question = self._claims.get(claim.question_id)
            if question and question.question_status == QuestionStatus.UNEXPLORED:
                question.question_status = QuestionStatus.ACTIVE

        logger.debug("Claim added: %s by %s (%s)", claim.id, claim.author, claim.type.value)
        return claim.id

    def add_from_new_claim_detail(
        self,
        detail: NewClaimDetail,
        author: str,
        round_num: int,
        responds_to: Optional[str] = None,
        operation: ClaimType = ClaimType.THESIS,
    ) -> str:
        """从 NewClaimDetail 创建完整的 Claim 并添加到图谱。"""
        claim = Claim(
            id="",  # 会由 add_claim 自动生成
            author=author,
            round_introduced=round_num,
            content=detail.content,
            evidence=detail.evidence,
            epistemic_layer=detail.epistemic_layer,
            depends_on=detail.depends_on,
            type=operation,
            responds_to=responds_to,
            status=ClaimStatus.UNCHALLENGED if operation == ClaimType.THESIS else ClaimStatus.ACTIVE,
        )
        return self.add_claim(claim)

    def update_status(self, claim_id: str, new_status: ClaimStatus) -> bool:
        """更新 Claim 的状态。返回是否成功。"""
        claim = self._claims.get(claim_id)
        if claim is None:
            return False
        claim.status = new_status
        logger.debug("Claim %s status → %s", claim_id, new_status.value)
        return True

    def mark_ignored(self, claim_id: str) -> bool:
        """将 Claim 标记为被忽略一次。如果忽略次数超过阈值，自动剪枝。"""
        claim = self._claims.get(claim_id)
        if claim is None:
            return False
        claim.mark_ignored()
        # 当 ignore_count >= 3 时，自动从活跃图谱剪枝
        if claim.ignore_count >= 3:
            claim.status = ClaimStatus.IGNORED
            logger.info("Claim %s auto-pruned (ignore_count=%d)", claim_id, claim.ignore_count)
        return True

    def advance_all_survival(self) -> None:
        """每轮结束时调用，推进所有活跃 Claim 的存活轮数。
        同时检查是否满足共识晋升条件，以及问题节点的状态流转。"""
        for claim in self._claims.values():
            if claim.status in (ClaimStatus.ACTIVE, ClaimStatus.UNCHALLENGED, ClaimStatus.CHALLENGED):
                claim.advance_survival()
                # 存活 4 轮以上且从未被挑战 → 晋升为共识
                if claim.survived_rounds >= 4 and claim.challenge_count == 0:
                    claim.status = ClaimStatus.CONSENSUS
                    logger.info("Claim %s promoted to CONSENSUS (survived %d rounds)",
                                claim.id, claim.survived_rounds)

        # 问题节点生命周期：检查是否应转为 well_covered
        for claim in self._claims.values():
            if claim.type != ClaimType.QUESTION:
                continue
            if claim.question_status != QuestionStatus.ACTIVE:
                continue
            coverage = self.get_question_coverage(claim.id)
            claims = self.get_claims_for_question(claim.id)
            # 覆盖度 > 0.7 且有至少 2 个不同作者 → well_covered
            authors = {c.author for c in claims}
            if coverage > 0.7 and len(authors) >= 2:
                claim.question_status = QuestionStatus.WELL_COVERED
                logger.info("Question %s marked WELL_COVERED (coverage=%.2f, authors=%d)",
                            claim.id, coverage, len(authors))

    def _author_defended_indirectly(self, claim: Claim) -> bool:
        """检查 Claim 的作者是否通过反驳挑战者间接捍卫了该 Claim。

        场景：Claim 1 (Agent A) 被 Claim 2 (Agent B) 挑战。
        Agent A 创建 Claim 3 反驳 Claim 2。Claim 3 是 Claim 1 的孙子节点。
        这算作 Agent A 对 Claim 1 的间接捍卫。
        """
        children = self.get_children(claim.id)
        for child in children:
            if child.type != ClaimType.REBUTTAL:
                continue
            # 检查挑战者的反驳是否被原作者进一步反驳
            grandchildren = self.get_children(child.id)
            for gc in grandchildren:
                if gc.author == claim.author and gc.type == ClaimType.REBUTTAL:
                    return True
        return False

    def check_abandoned(self, current_round: int, threshold: int = 3) -> list[Claim]:
        """检查并标记被放弃的 Claim（超过 threshold 轮未回应挑战）。
        返回被标记为 abandoned 的 Claim 列表。"""
        abandoned = []
        for claim in self._claims.values():
            if claim.status == ClaimStatus.CHALLENGED and claim.last_response_round is not None:
                # 检查作者是否通过间接捍卫（反驳挑战者）保护了该 Claim
                if self._author_defended_indirectly(claim):
                    continue
                rounds_since = current_round - claim.last_response_round
                if rounds_since >= threshold:
                    claim.status = ClaimStatus.ABANDONED
                    abandoned.append(claim)
                    logger.info("Claim %s marked ABANDONED (no response for %d rounds)",
                                claim.id, rounds_since)
        return abandoned

    # ============================================================
    #  持久化
    # ============================================================

    def to_dict(self) -> dict:
        """序列化为字典（用于 JSON 持久化）。"""
        return {
            "counter": self._counter,
            "claims": {cid: c.model_dump() for cid, c in self._claims.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> ClaimGraph:
        """从字典反序列化。"""
        graph = cls()
        graph._counter = data.get("counter", 0)
        for cid, cdata in data.get("claims", {}).items():
            graph._claims[cid] = Claim(**cdata)
        return graph

    def save_to_file(self, path: str | Path) -> None:
        """持久化到 JSON 文件。"""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        logger.debug("ClaimGraph saved to %s", p)

    @classmethod
    def load_from_file(cls, path: str | Path) -> ClaimGraph:
        """从 JSON 文件加载。文件不存在时返回空图。"""
        p = Path(path)
        if not p.exists():
            logger.debug("ClaimGraph file not found: %s, returning empty graph", p)
            return cls()
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls.from_dict(data)

    # ============================================================
    #  拓扑摘要（供 ContextManager 使用）
    # ============================================================

    def build_topology_summary(self, max_items: int = 20) -> str:
        """生成 Claim Graph 的拓扑摘要，用于注入到 Agent 上下文。

        输出格式示例：
          Claim 01 (active, observation): 错配理论有机制层证据
            └─ Rebuttal 02 (challenged): 事后追认使理论丧失区分能力
          Claim 03 (active, justification, [Unverified]): 可证伪性是科学性的必要条件
          [待处理] Claim 02 已 3 轮未被回应
        """
        lines: list[str] = []

        # 只展示活跃和被挑战的 Claim（最相关的）
        active_claims = [
            c for c in self._claims.values()
            if c.status in (ClaimStatus.ACTIVE, ClaimStatus.UNCHALLENGED,
                            ClaimStatus.CHALLENGED, ClaimStatus.CONSENSUS)
        ]

        # 按轮次排序，取前 max_items 个
        active_claims.sort(key=lambda c: c.round_introduced)
        shown = active_claims[:max_items]

        shown_ids = {c.id for c in shown}

        for claim in shown:
            # 构建标签
            tags = [claim.status.value, claim.epistemic_layer.value]
            if claim.grounding and claim.grounding != GroundingTag.VERIFIED:
                tags.append(f"[{claim.grounding.value}]")
            tag_str = ", ".join(tags)

            # 主行
            prefix = "  "
            lines.append(f"{prefix}Claim {claim.id} ({tag_str}): {claim.content}")

            # 子 Claim（回应关系）
            children = self.get_children(claim.id)
            for child in children:
                if child.id in shown_ids:
                    continue  # 已经在主列表中展示
                child_tags = [child.status.value]
                if child.grounding and child.grounding != GroundingTag.VERIFIED:
                    child_tags.append(f"[{child.grounding.value}]")
                child_tag_str = ", ".join(child_tags)
                op_label = child.type.value.capitalize()
                lines.append(f"{prefix}  └─ {op_label} {child.id} ({child_tag_str}): {child.content}")

        # 未回应提醒
        unresponded = [c for c in self._claims.values()
                       if c.status in (ClaimStatus.ACTIVE, ClaimStatus.CHALLENGED)
                       and c.last_response_round is None
                       and c.round_introduced < (max(c.round_introduced for c in self._claims.values()) if self._claims else 0)]
        if unresponded:
            lines.append("")
            lines.append("[待处理]")
            for c in unresponded[:5]:
                lines.append(f"  - Claim {c.id} 已 {c.survived_rounds} 轮未被回应")

        return "\n".join(lines) if lines else "（暂无论点）"
