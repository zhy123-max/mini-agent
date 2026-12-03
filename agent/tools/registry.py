# -*- coding: utf-8 -*-
"""工具注册中心: 统一管理 Agent 可用的工具 (OpenAI function-calling schema + 实现函数)"""
from agent.tools import crawler, web_fetch, web_search

# ---- 工具实现 ----
_TOOLS_IMPL = {
    "web_search": web_search.web_search,
    "web_fetch": web_fetch.fetch_markdown,
    "crawl_site": crawler.crawl_site,
}

# ---- 描述文件: 发给 LLM 的 JSON Schema ----
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "多搜索引擎融合的联网搜索。可同时调用 DuckDuckGo(库) / DuckDuckGo HTML / Bing 三"
                "个后端并融合去重排序。适合查询新闻、资料、代码、任何需要最新信息的问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": (
                "抓取指定 URL 的网页正文, 转为 Markdown 返回。"
                "用于阅读搜索结果中的具体网页内容。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的完整 http(s) 链接"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crawl_site",
            "description": (
                "广度优先爬取一个网站(同域限制, 遵守 robots.txt), "
                "返回多页的标题与摘要。用于了解一个站点/文档站的整体结构。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "起始 URL"},
                },
                "required": ["url"],
            },
        },
    },
]


def call_tool(name: str, args: dict) -> str:
    """按名称调用工具; 异常时返回错误文本而不是抛出, 保证 Agent 循环健壮"""
    impl = _TOOLS_IMPL.get(name)
    if impl is None:
        return f"未知工具: {name}"
    try:
        return str(impl(**args))
    except Exception as e:
        return f"工具 {name} 执行出错: {e}"
