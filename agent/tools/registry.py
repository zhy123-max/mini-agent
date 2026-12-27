# -*- coding: utf-8 -*-
"""工具注册中心: 统一管理 Agent 可用的工具 (OpenAI function-calling schema + 实现函数)

工具描述遵循"渐进式披露"原则: 只写清"何时用 / 返回什么",
具体操作步骤与判定方法放在技能手册里(由 read_skill 按需加载), 不堆进系统提示词。
"""
from agent import skills
from agent.tools import crawler, listing, web_extract, web_fetch, web_search

# ---- 工具实现 ----
_TOOLS_IMPL = {
    "web_search": web_search.web_search,
    "web_fetch": web_fetch.fetch_markdown,
    "web_extract": web_extract.extract,
    "crawl_site": crawler.crawl_site,
    "crawl_list": listing.crawl_list,
    "read_skill": skills.load,
}

_SKILL_NAMES = ", ".join(skills.names())

# ---- 描述文件: 发给 LLM 的 JSON Schema ----
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "多搜索引擎融合的联网搜索, 返回去重排序后的标题/链接/摘要。"
                "任何时候需要最新信息或不知道去哪找来源时先调用它。"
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
                "直接抓取指定 URL 的网页正文(HTML 转 Markdown), 也会列出页面图片链接。"
                "用于打开搜索结果, 核对原文细节。"
                "页面很长时(超过上限被截断)可传 focus: 优先保留包含这些词的段落, "
                "并在开头摘出命中片段, 适合在长文/报告里找具体数字或字段。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的完整 http(s) 链接"},
                    "focus": {"type": "string",
                              "description": "可选: 想在页面里找的关键词/短语(空格分隔多个), 长页面按它截取"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_extract",
            "description": (
                "云阅读服务: 由服务端渲染后再提取网页正文(Markdown)。"
                "当 web_fetch 失败、返回内容为空/只有 JS 壳、或被反爬拦截时用它再试一次。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string",
                            "description": "网页链接(多个链接用空格或换行分隔, 最多 4 个)"},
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
                "广度优先爬取一个站点(同域限制, 遵守 robots.txt), 返回多页标题与摘要。"
                "用于了解一个站点/文档站的整体结构。"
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
                "翻页抓取列表栏目页(通知公告/新闻列表等, 自动按 list.htm, list2.htm... 翻页), "
                "抽取每条日期+标题, 并按日期区间统计条数与月份分布。"
                "用于'某栏目某时间段内共有多少条'这类统计。"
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
    {
        "type": "function",
        "function": {
            "name": "read_skill",
            "description": (
                "读取一份任务操作手册(方法论, 不含答案)。"
                "遇到特定类型的任务且不确定稳妥做法时, 先读对应手册再动手。"
                f"可用手册: {_SKILL_NAMES}。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "手册名称"},
                },
                "required": ["name"],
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
