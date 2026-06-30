"""EdasOrchestratorBridge — 桥接现有 Orchestrator 和 EDAS AgentRuntime。

绞杀者模式：新旧系统共存，通过标志位切换。
  python -m src.main --use-edas --mode salon → 走 EDAS
  python -m src.main --mode salon → 走旧路径（默认）
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Any

_project_root = str(Path(__file__).parent.parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

logger = logging.getLogger(__name__)


class EdasOrchestratorBridge:
    """桥接入口。根据 --use-edas 标志选择执行路径。"""

    def __init__(self, config: Any) -> None:
        self.config = config

    def run(
        self,
        topic: str,
        agents: list[str],
        mode: str = "salon",
        use_edas: bool = False,
    ) -> None:
        """运行会话。"""
        if use_edas:
            if mode != "salon":
                logger.warning(f"EDAS 模式仅支持 salon，{mode} 将使用旧路径")
                self._run_legacy(topic, agents, mode)
            else:
                self._run_edas(topic, agents)
        else:
            self._run_legacy(topic, agents, mode)

    def _run_edas(self, topic: str, agents: list[str]) -> None:
        """走 EDAS 路径。"""
        from edas.runtime import AgentRuntime

        # 查找 salon.yaml 配置
        config_path = Path(_project_root) / "config" / "modes" / "salon.yaml"
        if not config_path.exists():
            logger.error(f"配置文件不存在: {config_path}")
            return

        # 创建 LLM 客户端
        llm = self._create_llm_client()

        # 创建 Runtime
        runtime = AgentRuntime.from_config(str(config_path), llm_client=llm)

        # 运行
        result = runtime.run(topic, agents)
        logger.info(f"EDAS 会话完成: {result.total_rounds} 轮, {len(result.transcript)} 条事件")

    def _run_legacy(self, topic: str, agents: list[str], mode: str) -> None:
        """走旧路径。"""
        from src.core.orchestrator import Orchestrator

        orchestrator = Orchestrator(self.config)
        orchestrator.run(topic, agents, mode)

    def _create_llm_client(self) -> Any:
        """从配置创建 LLM 客户端。"""
        try:
            from src.llm.client import LLMClient
            from src.config import LLMConfig

            if hasattr(self.config, 'llm'):
                llm_config = self.config.llm
            else:
                llm_config = LLMConfig()

            return LLMClient(config=llm_config)
        except Exception as e:
            logger.warning(f"无法创建 LLM 客户端: {e}，将使用模拟模式")
            return None
