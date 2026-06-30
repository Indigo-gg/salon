"""ClaimGraphProjection — 包装现有 ClaimGraph 为 Projection。

这是 GMARA → EDAS 迁移的关键验证点。
相同事件序列 → ClaimGraphProjection 状态 必须与直接操作 ClaimGraph 状态一致。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from edas.projections.base import Projection
from edas.types import Event, ModeState

# 添加项目根目录到路径，以便导入现有模块
_project_root = str(Path(__file__).parent.parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from src.core.claim_graph import ClaimGraph
from src.core.claim_types import ClaimType, NewClaimDetail


class ClaimNodeState(ModeState):
    """单个 Claim 的状态快照。"""
    id: str
    author: str
    content: str
    type: str
    status: str
    responds_to: str | None = None
    challenge_count: int = 0
    survived_rounds: int = 0
    question_id: str = ""


class ClaimGraphState(ModeState):
    """ClaimGraph 的类型化状态快照。"""
    nodes: list[ClaimNodeState]
    focus_question: str | None = None
    novelty_score: float = 0.0
    unresponded_pressure: dict[str, list[str]] = {}  # agent_id -> [claim_ids]
    claim_count_by_status: dict[str, int] = {}


class ClaimGraphProjection(Projection):
    """包装现有 ClaimGraph，所有写操作通过 Event。

    迁移策略：
    - 内部持有现有 ClaimGraph 实例
    - _process_event() 将 Event 翻译为 ClaimGraph 操作
    - get_state() 从 ClaimGraph 提取类型化快照
    - 支持从现有 ClaimGraph 实例初始化（便于迁移）
    """

    projection_id = "claim_graph"

    def __init__(self, legacy_graph: ClaimGraph | None = None) -> None:
        super().__init__()
        self._graph = legacy_graph or ClaimGraph()

    def _process_event(self, event: Event) -> None:
        """将 Event 翻译为 ClaimGraph 操作。"""
        if event.type == "speech":
            self._handle_speech_event(event)
        elif event.type == "claim_status_update":
            self._handle_status_update(event)
        # 注意：round_end 的 advance_all_survival 在 _on_event_side_effect 中处理
        # 回放时会自动跳过

    def _on_event_side_effect(self, event: Event) -> None:
        """轮次结束时推进 survival。回放时自动跳过。"""
        if event.type == "round_end":
            self._graph.advance_all_survival()

    def _handle_speech_event(self, event: Event) -> None:
        """处理发言事件中的 claim 操作。"""
        payload = event.payload

        # 处理主操作
        operation = payload.get("operation")
        if operation and operation != "ignore":
            content = payload.get("content", "")
            responds_to = payload.get("responds_to")
            target_claim_id = payload.get("target_claim_id")

            try:
                op_type = ClaimType(operation)
            except ValueError:
                return

            detail = NewClaimDetail(
                content=content or payload.get("speech", ""),
                evidence=payload.get("evidence", []),
            )

            self._graph.add_from_new_claim_detail(
                detail=detail,
                author=event.agent_id,
                round_num=event.round,
                responds_to=responds_to or target_claim_id,
                operation=op_type,
            )

        # 处理附带的新 claims
        for new_claim in payload.get("new_claims", []):
            detail = NewClaimDetail(
                content=new_claim.get("content", ""),
                evidence=new_claim.get("evidence", []),
            )
            self._graph.add_from_new_claim_detail(
                detail=detail,
                author=event.agent_id,
                round_num=event.round,
            )

    def _handle_status_update(self, event: Event) -> None:
        """处理显式的状态更新事件。"""
        payload = event.payload
        claim_id = payload.get("claim_id")
        new_status = payload.get("status")
        if claim_id and new_status:
            self._graph.update_status(claim_id, new_status)

    def get_state(self) -> ClaimGraphState:
        """从 ClaimGraph 提取类型化状态。"""
        all_claims = self._graph.get_all()

        nodes = [
            ClaimNodeState(
                id=c.id,
                author=c.author,
                content=c.content,
                type=c.type.value,
                status=c.status.value,
                responds_to=c.responds_to,
                challenge_count=c.challenge_count,
                survived_rounds=c.survived_rounds,
                question_id=c.question_id,
            )
            for c in all_claims
        ]

        # 焦点问题
        focus = self._graph.get_focus_question()
        focus_text = focus.content if focus else None

        # 未回应压力
        pressure: dict[str, list[str]] = {}
        for claim in all_claims:
            if claim.status.value == "challenged":
                author = claim.author
                if author not in pressure:
                    pressure[author] = []
                pressure[author].append(claim.id)

        return ClaimGraphState(
            nodes=nodes,
            focus_question=focus_text,
            novelty_score=self._graph.compute_novelty(),
            unresponded_pressure=pressure,
            claim_count_by_status=self._graph.count_by_status(),
        )

    def reset(self) -> None:
        self._graph = ClaimGraph()

    def load_snapshot(self, data: dict[str, Any]) -> None:
        """从快照恢复。内部使用 ClaimGraph.from_dict()。"""
        if "claims" in data:
            self._graph = ClaimGraph.from_dict(data)
        else:
            # 从 model_dump() 的格式恢复
            self._graph = ClaimGraph()

    # ── 直接访问（兼容旧代码）──────────────────

    @property
    def graph(self) -> ClaimGraph:
        """直接访问内部 ClaimGraph（仅用于桥接旧代码）。"""
        return self._graph
