
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from src.config import ConversationStreamConfig


@dataclass
class Message:
    id: str
    round: int
    timestamp: str
    agent_id: str
    agent_name: str
    agent_role: str
    content: str
    speech_type: str
    mentions: list[str] = field(default_factory=list)
    review: str | None = None
    thought: str | None = None
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "round": self.round,
            "timestamp": self.timestamp,
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "agent_role": self.agent_role,
            "content": self.content,
            "speech_type": self.speech_type,
            "mentions": self.mentions,
        }
        if self.review:
            d["review"] = self.review
        if self.thought:
            d["thought"] = self.thought
        if self.metadata:
            d["metadata"] = self.metadata
        return d

    def to_prompt_line(self) -> str:
        if self.agent_role == "host":
            return f"★ [主持人 / HOST] {self.content}"
        return f"[{self.agent_name}] {self.content}"


@dataclass
class Summary:
    text: str
    from_round: int
    to_round: int


class ConversationStream:
    def __init__(self, config: ConversationStreamConfig):
        self.messages: list[Message] = []
        self.summaries: list[Summary] = []
        self.summary_batch_size = config.summary_batch_size
        self._total_summarized_count: int = 0  # 已总结消息的实际总数（compaction 不影响）

    def add_message(self, message: Message) -> None:
        self.messages.append(message)

    @property
    def regular_messages(self) -> list[Message]:
        return [m for m in self.messages if m.speech_type != "intent"]

    def get_recent_messages(self, max_rounds: int = 3) -> list[Message]:
        """Return messages from the last max_rounds rounds."""
        return self.get_recent_round_messages(max_rounds)

    def get_summarized_history(self) -> str:
        if not self.summaries:
            return ""
        return "\n".join(f"[Summary rounds {s.from_round}-{s.to_round}] {s.text}" for s in self.summaries)

    def get_all_messages_text(self) -> str:
        return "\n".join(m.to_prompt_line() for m in self.messages if m.speech_type != "intent")

    def get_recent_messages_text(self, max_rounds: int = 3) -> str:
        return "\n".join(m.to_prompt_line() for m in self.get_recent_messages(max_rounds) if m.speech_type != "intent")

    def get_recent_messages_brief(self, n: int = 3, max_chars: int = 80) -> str:
        """Condensed recent messages for intent generation. Truncates each message."""
        recent = self.get_recent_round_messages(max_rounds=2)[-n:]
        lines = []
        for m in recent:
            content = m.content[:max_chars] + ("..." if len(m.content) > max_chars else "")
            lines.append(f"[{m.agent_name}] {content}")
        return "\n".join(lines)

    def get_last_round_summary(self) -> str:
        """返回最新一条摘要的文本，用于意图收集的精简 context。"""
        if not self.summaries:
            return ""
        return self.summaries[-1].text

    def get_recent_round_messages(self, max_rounds: int = 2) -> list[Message]:
        """返回最近 N 轮的完整消息（按轮次过滤）。"""
        regular = self.regular_messages
        if not regular:
            return []
        last_round = regular[-1].round
        cutoff_round = last_round - max_rounds + 1
        return [m for m in regular if m.round >= cutoff_round]

    def count_rounds_since_last_spoke(self, agent_id: str) -> int:
        regular = self.regular_messages
        for i in range(len(regular) - 1, -1, -1):
            if regular[i].agent_id == agent_id:
                return len(regular) - 1 - i
        return len(regular)

    def count_recent_mentions(self, agent_id: str, window: int = 3) -> int:
        recent = self.regular_messages[-window:]
        count = 0
        for msg in recent:
            if agent_id in msg.mentions:
                count += 1
        return count

    def was_directly_asked(self, agent_id: str) -> bool:
        regular = self.regular_messages
        if not regular:
            return False
        last = regular[-1]
        return agent_id in last.mentions and last.speech_type == "question"

    def count_consecutive_speaks(self, agent_id: str) -> int:
        count = 0
        for msg in reversed(self.regular_messages):
            if msg.agent_id == agent_id:
                count += 1
            else:
                break
        return count

    def get_messages_for_summarization(self, max_rounds: int) -> list[Message] | None:
        """Return the oldest batch of messages older than max_rounds, or None."""
        regular = self.regular_messages
        if not regular:
            return None
        last_round = regular[-1].round
        cutoff = last_round - max_rounds + 1
        old_messages = [m for m in regular if m.round < cutoff]
        # 使用实际已总结消息数（compaction 合并 summary 不影响此计数）
        already_summarized = self._total_summarized_count
        unsummarized = old_messages[already_summarized:]
        if len(unsummarized) >= self.summary_batch_size:
            return unsummarized[:self.summary_batch_size]
        return None

    def add_summary(self, text: str, from_round: int, to_round: int) -> None:
        self.summaries.append(Summary(text=text, from_round=from_round, to_round=to_round))
        self._total_summarized_count += self.summary_batch_size
        # Compress old summaries when there are too many (>5), merge oldest 2 into 1
        if len(self.summaries) > 5:
            old = self.summaries[:2]
            combined = "\n".join(s.text for s in old)
            self.summaries = [Summary(
                text=combined,
                from_round=old[0].from_round,
                to_round=old[-1].to_round,
            )] + self.summaries[2:]

    @property
    def round_count(self) -> int:
        regular = self.regular_messages
        if not regular:
            return 0
        return regular[-1].round


# ---------------------------------------------------------------------------
# 问题集（Question Episode）—— v2 新增
# ---------------------------------------------------------------------------


@dataclass
class EpisodeOutcome:
    """问题集的结果——由记录员在问题切换时提取。"""
    positions_emerged: list[str] = field(default_factory=list)  # 涌现的立场
    unresolved_tension: str = ""                                # 未解决的张力
    coverage_quality: str = "unknown"                           # deep/surface/touched


@dataclass
class QuestionEpisode:
    """问题集——一个语义完整的讨论单元。"""
    question_id: str               # 关联的议程图节点 ID
    question: str                  # 问题文本
    intent: str                    # 讨论意图
    speech_ids: list[str] = field(default_factory=list)  # 发言 ID 列表
    outcome: EpisodeOutcome | None = None
    start_round: int = 0
    end_round: int = 0


class EpisodeTracker:
    """追踪发言与问题集的映射关系。"""

    def __init__(self):
        self.episodes: dict[str, QuestionEpisode] = {}
        self.speech_mapping: dict[str, tuple[str, list[str]]] = {}
        # speech_id -> (primary_episode_id, [cross_reference_ids])
        self._current_episode_id: str | None = None

    def create_episode(
        self,
        question_id: str,
        question: str,
        intent: str,
        start_round: int = 0,
    ) -> QuestionEpisode:
        """创建新的问题集。"""
        episode = QuestionEpisode(
            question_id=question_id,
            question=question,
            intent=intent,
            start_round=start_round,
        )
        self.episodes[question_id] = episode
        self._current_episode_id = question_id
        return episode

    def get_current_episode(self) -> QuestionEpisode | None:
        """获取当前活跃问题集。"""
        if self._current_episode_id:
            return self.episodes.get(self._current_episode_id)
        return None

    def map_speech(
        self,
        speech_id: str,
        primary_episode: str,
        cross_references: list[str] | None = None,
    ) -> None:
        """记录员标注发言归属。"""
        self.speech_mapping[speech_id] = (
            primary_episode,
            cross_references or [],
        )
        # 同时加入对应问题集的 speech_ids
        if primary_episode in self.episodes:
            self.episodes[primary_episode].speech_ids.append(speech_id)

    def close_episode(self, question_id: str, end_round: int, outcome: EpisodeOutcome | None = None) -> None:
        """关闭问题集。"""
        if question_id in self.episodes:
            self.episodes[question_id].end_round = end_round
            if outcome:
                self.episodes[question_id].outcome = outcome
            if self._current_episode_id == question_id:
                self._current_episode_id = None

    def get_episode_speeches(self, question_id: str, stream: ConversationStream) -> list[Message]:
        """获取某个问题集的所有发言。"""
        episode = self.episodes.get(question_id)
        if not episode:
            return []
        speech_set = set(episode.speech_ids)
        return [m for m in stream.messages if m.id in speech_set]

    def get_speech_episode(self, speech_id: str) -> tuple[str, list[str]] | None:
        """获取发言的归属问题集。"""
        return self.speech_mapping.get(speech_id)

    def save_to_file(self, path: str) -> None:
        """将 EpisodeTracker 保存为 JSON 文件。"""
        import json
        from pathlib import Path as _Path
        data = {
            "current_episode_id": self._current_episode_id,
            "episodes": {
                qid: {
                    "question_id": ep.question_id,
                    "question": ep.question,
                    "intent": ep.intent,
                    "speech_ids": ep.speech_ids,
                    "start_round": ep.start_round,
                    "end_round": ep.end_round,
                    "outcome": {
                        "positions_emerged": ep.outcome.positions_emerged,
                        "unresolved_tension": ep.outcome.unresolved_tension,
                        "coverage_quality": ep.outcome.coverage_quality,
                    } if ep.outcome else None,
                }
                for qid, ep in self.episodes.items()
            },
            "speech_mapping": {
                sid: {"primary": primary, "cross_refs": cross_refs}
                for sid, (primary, cross_refs) in self.speech_mapping.items()
            },
        }
        p = _Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load_from_file(cls, path: str) -> EpisodeTracker | None:
        """从 JSON 文件加载 EpisodeTracker。返回 None 如果文件不存在或解析失败。"""
        import json
        from pathlib import Path as _Path
        p = _Path(path)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            tracker = cls()
            tracker._current_episode_id = data.get("current_episode_id")
            # 恢复 episodes
            for qid, ep_data in data.get("episodes", {}).items():
                outcome = None
                if ep_data.get("outcome"):
                    o = ep_data["outcome"]
                    outcome = EpisodeOutcome(
                        positions_emerged=o.get("positions_emerged", []),
                        unresolved_tension=o.get("unresolved_tension", ""),
                        coverage_quality=o.get("coverage_quality", "unknown"),
                    )
                tracker.episodes[qid] = QuestionEpisode(
                    question_id=ep_data["question_id"],
                    question=ep_data["question"],
                    intent=ep_data.get("intent", ""),
                    speech_ids=ep_data.get("speech_ids", []),
                    start_round=ep_data.get("start_round", 0),
                    end_round=ep_data.get("end_round", 0),
                    outcome=outcome,
                )
            # 恢复 speech_mapping
            for sid, mapping in data.get("speech_mapping", {}).items():
                tracker.speech_mapping[sid] = (
                    mapping["primary"],
                    mapping.get("cross_refs", []),
                )
            return tracker
        except Exception as e:
            logger.warning(f"[EpisodeTracker] Failed to load from {path}: {e}")
            return None
