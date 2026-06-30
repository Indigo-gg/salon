"""EDAS 测试共享 fixtures。"""
import sys
from pathlib import Path

import pytest

# 确保 src 在路径中
_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from edas.types import Event, ModeState


class SimpleState(ModeState):
    """通用测试状态。"""
    name: str = "test"
    alive: bool = True
    room: str | None = "书房"
    inventory: list[str] = []


@pytest.fixture
def simple_state():
    return SimpleState()


@pytest.fixture
def make_event():
    """工厂 fixture：创建事件。"""
    def _make(**kwargs):
        defaults = dict(type="speech", agent_id="A", payload={}, visible_to=["*"])
        defaults.update(kwargs)
        return Event(**defaults)
    return _make
