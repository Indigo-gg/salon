"""网络搜索工具：基于 Tavily API 的信息检索。

用法：
    from src.tools.search import WebSearchTool

    tool = WebSearchTool(api_key="tvly-...", max_results=3)
    results = tool.search_sync("佛学 因缘果报 现代应用")
    text = tool.format_results(results)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

TAVILY_API_URL = "https://api.tavily.com/search"


@dataclass
class SearchResult:
    """一条搜索结果。"""
    title: str
    url: str
    snippet: str


class WebSearchTool:
    """基于 Tavily API 的网络搜索工具。"""

    def __init__(self, api_key: str, max_results: int = 3, timeout: float = 15.0, proxy: str = ""):
        self.api_key = api_key
        self.max_results = max_results
        self.timeout = timeout
        self.proxy = self._normalize_proxy(proxy)

    @staticmethod
    def _normalize_proxy(proxy: str) -> str | None:
        """规范化代理地址。支持只写端口号（如 '10808' → 'http://127.0.0.1:10808'）。"""
        if not proxy:
            return None
        proxy = proxy.strip()
        # 只写了端口号 → 自动补全
        if proxy.isdigit():
            return f"http://127.0.0.1:{proxy}"
        # 缺少 scheme → 补上 http://
        if not proxy.startswith(("http://", "https://", "socks5://")):
            return f"http://{proxy}"
        return proxy

    def _make_client(self, async_client: bool = False):
        """创建 httpx 客户端，自动处理代理配置。"""
        kwargs = {"timeout": self.timeout}
        if self.proxy:
            kwargs["proxy"] = self.proxy
            kwargs["trust_env"] = False  # 显式代理时不读系统代理
        else:
            # 不信任系统代理（Windows 注册表 WinINET 设置可能导致 SSL 超时）
            # 如需走系统代理，请显式在配置中填写 proxy 地址
            kwargs["trust_env"] = False
        if async_client:
            return httpx.AsyncClient(**kwargs)
        return httpx.Client(**kwargs)

    def search_sync(self, query: str) -> list[SearchResult]:
        """同步搜索。返回 SearchResult 列表，失败时返回空列表。"""
        try:
            with self._make_client() as client:
                resp = client.post(
                    TAVILY_API_URL,
                    json={
                        "api_key": self.api_key,
                        "query": query,
                        "max_results": self.max_results,
                        "search_depth": "basic",
                        "include_answer": False,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            results = []
            for item in data.get("results", []):
                results.append(SearchResult(
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    snippet=item.get("content", "")[:800],
                ))
            logger.info(f"Search '{query}' returned {len(results)} results")
            return results

        except Exception as e:
            logger.warning(f"Search failed for '{query}': {e}")
            return []

    async def search(self, query: str) -> list[SearchResult]:
        """异步搜索。返回 SearchResult 列表，失败时返回空列表。"""
        try:
            async with self._make_client(async_client=True) as client:
                resp = await client.post(
                    TAVILY_API_URL,
                    json={
                        "api_key": self.api_key,
                        "query": query,
                        "max_results": self.max_results,
                        "search_depth": "basic",
                        "include_answer": False,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            results = []
            for item in data.get("results", []):
                results.append(SearchResult(
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    snippet=item.get("content", "")[:800],
                ))
            logger.info(f"Search '{query}' returned {len(results)} results")
            return results

        except Exception as e:
            logger.warning(f"Search failed for '{query}': {e}")
            return []

    def format_results(self, results: list[SearchResult], max_snippet: int = 600) -> str:
        """将搜索结果格式化为可注入 prompt 的文本。精炼版：标题+摘要+来源。"""
        if not results:
            return ""
        lines = []
        for i, r in enumerate(results, 1):
            if len(r.snippet) > max_snippet:
                # 优先在句末标点处截断，保持语句完整
                truncated = r.snippet[:max_snippet]
                cut = -1
                for sep in ["。", ".", "？", "?", "！", "!", "；", ";"]:
                    pos = truncated.rfind(sep)
                    if pos > max_snippet * 0.5:
                        cut = max(cut, pos)
                snippet = truncated[:cut + 1] if cut >= 0 else truncated.rsplit("，", 1)[0]
            else:
                snippet = r.snippet
            # 提取域名作为来源标识
            from urllib.parse import urlparse
            domain = urlparse(r.url).netloc.replace("www.", "")
            lines.append(f"{i}. [{domain}] {r.title}：{snippet}")
        return "\n".join(lines)

    def format_results_brief(self, results: list[SearchResult]) -> str:
        """极简格式：仅标题和来源，用于白板等空间受限的场景。"""
        if not results:
            return ""
        from urllib.parse import urlparse
        lines = []
        for r in results:
            domain = urlparse(r.url).netloc.replace("www.", "")
            lines.append(f"- {r.title}（{domain}）")
        return "\n".join(lines)


class SearchTool:
    """搜索工具适配器——实现 Tool 接口，包装 WebSearchTool。

    供 Agent 工作循环调用。Agent 通过 tool_call 请求搜索，
    SearchTool 执行搜索并返回格式化的结果。
    """

    def __init__(self, web_search_tool: WebSearchTool):
        self._tool = web_search_tool

    @property
    def name(self) -> str:
        return "search"

    @property
    def description(self) -> str:
        return "搜索网络获取具体事实、研究数据或案例。输入：{\"queries\": [\"关键词1\", \"关键词2\"]}"

    def execute(self, input: dict) -> str:
        """执行搜索。input 格式：{"queries": ["关键词1", "关键词2"]}"""
        queries = input.get("queries", [])
        if not queries:
            return "错误：请在 queries 中提供搜索关键词"

        if isinstance(queries, str):
            queries = [queries]

        all_results = []
        for query in queries[:2]:  # 最多2个搜索词
            results = self._tool.search_sync(query)
            all_results.extend(results)

        if not all_results:
            return "搜索无结果。请基于你已有的知识发言。"

        formatted = self._tool.format_results(all_results)
        return (
            f"以下是搜索结果。请从中提取对你论点最有用的关键事实，"
            f"直接融入你的发言中，并在提及来源时用括号标注出处域名。"
            f"不要逐条罗列搜索结果，只用你需要的部分。\n\n"
            f"{formatted}"
        )
