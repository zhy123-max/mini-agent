# -*- coding: utf-8 -*-
"""工具注册中心: 统一管理 Agent 可用的工具 (OpenAI function-calling schema + 实现函数)"""
from agent.tools import crawler, listing, web_fetch, web_search

# ---- 工具实现 ----
_TOOLS_IMPL = {
    "web_search": web_search.web_search,
    "web_fetch": web_fetch.fetch_markdown,
    "crawl_site": crawler.crawl_site,
    "crawl_list": listing.crawl_list,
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
    {
        "type": "function",
        "function": {
            "name": "crawl_list",
            "description": (
                "翻页抓取一个网站的列表栏目页(如 通知公告/新闻列表), 自动按 list.htm, list2.htm, "
                "list3.htm... 翻页, 抽取每条日期+标题, 并按日期区间统计条数。"
                "专门用于回答'某官网某栏目在某时间段内共发布多少条通知/新闻'这类问题: "
                "把栏目列表页 URL、起止日期传进来, 一次调用即可得到准确条数与清单。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "列表栏目首页 URL (http(s) 完整链接)"},
                    "start": {"type": "string", "description": "起始日期 YYYY-MM-DD (含)"},
                    "end": {"type": "string", "description": "结束日期 YYYY-MM-DD (含)"},
                    "kw": {"type": "string", "description": "可选: 只统计标题包含该关键词的条目"},
                },
                "required": ["url"],
            },
        },
    },
]


def _normalize_args(name: str, args: dict) -> dict:
    """模型按 schema 传 url, 而 crawl_site 的实现参数名是 start_url: 统一在此转换"""
    if name == "crawl_site" and isinstance(args, dict) and "url" in args \
            and "start_url" not in args:
        args = dict(args)
        args["start_url"] = args.pop("url")
    return args


def call_tool(name: str, args: dict) -> str:
    """按名称调用工具; 异常时返回错误文本而不是抛出, 保证 Agent 循环健壮"""
    impl = _TOOLS_IMPL.get(name)
    if impl is None:
        return f"未知工具: {name}"
    args = _normalize_args(name, args or {})
    try:
        return str(impl(**args))
    except Exception as e:
        return f"工具 {name} 执行出错: {e}"
