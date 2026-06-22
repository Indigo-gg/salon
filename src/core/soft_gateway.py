"""柔性输出网关（Soft-Constraint Gateway）——JSON 校验 + 降级重试。

职责：
- 校验 Agent 输出的 JSON 格式是否合法
- 最多重试 2 次（第 1 次注入修正指令 + 降低 Temperature，第 2 次接受并记录 warning）
- 绝对不能出现无限重试循环

设计原则：
- 这是防崩溃的保险丝，不是质量过滤器
- 只校验格式，不校验语义（语义校验由 ClaimValidator 负责）
- 第 2 次失败后强制接受，记录 warning，继续讨论
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class GatewayResult:
    """网关处理结果。"""
    success: bool
    data: Any = None  # 校验通过的数据
    retries: int = 0  # 重试次数
    warnings: list[str] = field(default_factory=list)
    accepted_as_is: bool = False  # 是否在降级后强制接受


class SoftGateway:
    """柔性输出网关——JSON 格式校验 + 降级重试。"""

    def __init__(self, max_retries: int = 2) -> None:
        self._max_retries = max_retries

    def validate_and_retry(
        self,
        raw_output: str,
        parse_fn: callable,
        retry_fn: callable | None = None,
        agent_name: str = "unknown",
    ) -> GatewayResult:
        """校验并重试。

        Args:
            raw_output: Agent 的原始输出（可能是 JSON 字符串或其他格式）
            parse_fn: 解析函数，签名为 (str) -> Any，失败时 raise Exception
            retry_fn: 重试函数，签名为 (str, int) -> str，
                      参数为 (修正指令, 已重试次数)，返回新的输出。
                      如果为 None，跳过重试直接接受。
            agent_name: Agent 名称（用于日志）

        Returns:
            GatewayResult
        """
        warnings: list[str] = []
        last_error: Optional[str] = None

        # 第 0 次尝试：直接解析
        try:
            data = parse_fn(raw_output)
            return GatewayResult(success=True, data=data, retries=0)
        except Exception as e:
            last_error = str(e)
            logger.info("[%s] 首次解析失败: %s", agent_name, last_error[:200])

        # 重试循环（最多 max_retries 次）
        for retry in range(1, self._max_retries + 1):
            if retry_fn is None:
                # 无重试函数，直接接受原始输出
                warnings.append(f"无重试函数，第 {retry} 次失败后强制接受")
                logger.warning("[%s] 无重试函数，强制接受原始输出", agent_name)
                return GatewayResult(
                    success=True,
                    data=raw_output,
                    retries=retry,
                    warnings=warnings,
                    accepted_as_is=True,
                )

            # 构建修正指令
            correction_hint = self._build_correction_hint(last_error, retry)

            try:
                # 调用重试
                new_output = retry_fn(correction_hint, retry)
                data = parse_fn(new_output)
                warnings.append(f"第 {retry} 次重试成功")
                logger.info("[%s] 第 %d 次重试成功", agent_name, retry)
                return GatewayResult(
                    success=True,
                    data=data,
                    retries=retry,
                    warnings=warnings,
                )
            except Exception as e:
                last_error = str(e)
                logger.info("[%s] 第 %d 次重试失败: %s", agent_name, retry, last_error[:200])

        # 所有重试用尽，强制接受
        warnings.append(f"重试 {self._max_retries} 次后强制接受")
        logger.warning("[%s] 重试 %d 次后强制接受原始输出", agent_name, self._max_retries)
        return GatewayResult(
            success=True,
            data=raw_output,
            retries=self._max_retries,
            warnings=warnings,
            accepted_as_is=True,
        )

    @staticmethod
    def _build_correction_hint(error: str, retry_num: int) -> str:
        """构建修正指令。"""
        hints = []

        # 常见错误类型的修正提示
        if "json" in error.lower() or "parse" in error.lower() or "expecting" in error.lower():
            hints.append("请确保输出是合法的 JSON 格式。不要在 JSON 前后添加多余的文字。")

        if "field required" in error.lower() or "missing" in error.lower():
            hints.append("请确保所有必填字段都已填写。")

        if "enum" in error.lower() or "value is not a valid" in error.lower():
            hints.append("请确保字段值在允许的范围内。")

        if not hints:
            hints.append("请检查输出格式是否正确。")

        if retry_num >= 2:
            hints.append("这是最后一次重试机会，请尽量输出合规的 JSON。")

        return "解析失败：" + " ".join(hints)
