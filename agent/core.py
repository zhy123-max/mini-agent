# -*- coding: utf-8 -*-
"""Agent 核心循环 (harness): 观察 -> LLM 决策 -> 调用工具 -> 把结果喂回 LLM -> 循环

流程图:
  用户提问 -> [LLM 思考] -> 需要工具? -> 是: 执行工具 -> 结果拼回消息 -> 再进 LLM
                                    -> 否: 输出最终回答
为防止失控, 最多循环 max_tool_rounds 轮。
无 API Key 时自动降级为检索式问答(离线模式): 规则识别问题类型后直接调用工具作答。
"""
import json
import re
from urllib.parse import urlparse

import config
from agent import llm
from agent.tools.registry import TOOLS_SCHEMA, call_tool
from agent.tools.web_search import web_search_items

SYSTEM_PROMPT = (
    "你是一个以爬虫/联网能力为核心的命令行小助手 mini-agent。\n"
    "你有三个工具:\n"
    "1. web_search: 多引擎融合联网搜索(DuckDuckGo + Bing, 去重排序);\n"
    "2. web_fetch: 抓取网页正文转 Markdown;\n"
    "3. crawl_site: 广度优先爬取站点摘要。\n"
    "使用规则:\n"
    "- 涉及实时信息、外部链接、最新资料时必须调用工具, 不要凭记忆编造;\n"
    "- 回答搜索类问题时, 先 web_search, 需要细节再用 web_fetch 打开具体网页;\n"
    "- 引用信息时注明来源链接;\n"
    "- 用简体中文回答, 简洁准确。"
)


class Agent:
    def __init__(self):
        self.history: list[dict] = []  # 多轮对话记忆

    # ---- 对外主入口 ----
    def chat(self, user_input: str, on_event=None) -> str:
        """处理一条用户输入, 返回最终回复。

        on_event(kind, data) 用于向 CLI 回传过程事件:
          kind="tool_call"  data=(name, args)
          kind="tool_result" data=(name, 截断后的结果)
        """
        if not config.get("llm_enabled"):
            return self._offline_answer(user_input, on_event)

        messages = (
            [{"role": "system", "content": SYSTEM_PROMPT}]
            + self.history[-config.get("max_history") * 2:]
            + [{"role": "user", "content": user_input}]
        )

        final_text = ""
        for _round in range(config.get("max_tool_rounds")):
            choice = llm.chat(messages, tools=TOOLS_SCHEMA)

            tool_calls = llm.extract_tool_calls(choice)
            assistant_msg = choice["message"]

            if not tool_calls:  # LLM 给出最终回答, 结束循环
                final_text = llm.extract_text(choice)
                break

            # 把含 tool_calls 的 assistant 消息原样放回历史
            messages.append(assistant_msg)

            for tc in tool_calls:
                fn = tc["function"]
                name = fn["name"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}

                if on_event:
                    on_event("tool_call", (name, args))

                result = call_tool(name, args)
                if on_event:
                    on_event("tool_result", (name, result[:300]))

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", ""),
                    "content": result[:config.get("fetch_max_chars") * 2],
                })
        else:
            final_text = llm.extract_text(choice) or (
                f"已达最大工具调用轮数({config.get('max_tool_rounds')}), 请缩小问题范围后重试。"
            )

        # 维护对话记忆
        self.history.append({"role": "user", "content": user_input})
        self.history.append({"role": "assistant", "content": final_text})
        return final_text

    def reset(self):
        self.history.clear()

    # ================================================================
    # 检索式问答 (无 Key 离线降级模式)
    # 思路: 规则识别问题类型 -> 提取关键词 -> 搜索/抓取 -> 摘取式作答(附来源)
    # ================================================================

    _FRAMES = [  # 常见问句框架, 从问题中剥离得到纯关键词
        "帮我查一下", "请问一下", "请问", "帮我", "查一下", "告诉我",
        "是什么意思", "是什么东西", "是什么", "是干嘛的", "干嘛的",
        "是做什么的", "做什么用的", "介绍一下", "介绍一下", "介绍",
        "的官网是什么", "官网是什么", "的官方网站", "官方网站",
        "的官网", "官网", "的主页", "主页", "官方网址",
        "的最新版本号是多少", "最新版本是多少", "版本号是多少",
        "最新版本号", "最新版本", "的版本号", "版本号", "版本",
        "是多少", "这个网站", "这个", "网站", "吗", "呢", "啊",
    ]

    @staticmethod
    def _keywords(question: str) -> str:
        """剥离问句框架, 提取核心关键词"""
        q = question.strip()
        changed = True
        while changed:
            changed = False
            for f in Agent._FRAMES:
                if f in q:
                    q = q.replace(f, " ")
                    changed = True
        q = re.sub(r"\s+", " ", q).strip(" 的了吗呢啊,，。?？!！")
        return q

    @staticmethod
    def _looks_gibberish(kw: str) -> bool:
        """检测疑似乱码关键词: 长英文词字符重复度过高 (如 xxxxxxxxx)"""
        for t in re.findall(r"[A-Za-z]{4,}", kw):
            if len(set(t.lower())) / len(t) < 0.4:
                return True
        return False

    def _offline_answer(self, question: str, on_event=None) -> str:
        kw = self._keywords(question)
        has_url_hint = bool(re.search(r"[A-Za-z0-9\-]+\.[a-z]{2,}", kw or question))

        if not kw:
            return ("(无 Key 离线模式) 我听不懂这个问题。你可以问我:\n"
                    "- xxx 的官网是什么\n- xxx 最新版本号是多少\n- Docker 是什么\n"
                    "或直接用 /search /fetch /crawl 命令。配置 LLM API Key 后可自由提问。")

        if self._looks_gibberish(kw):
            return (f"检索关键词 **{kw}** 看起来像是无效输入(疑似乱码), "
                    "搜索没有意义, 我拒绝瞎编。\n"
                    "请换个正常的关键词, 例如 `/search Python 爬虫教程`。")

        def _emit(name, args, result):
            if on_event:
                on_event("tool_call", (name, args))
                on_event("tool_result", (name, str(result)[:300]))

        # ---- 类型 1: 版本类问题 -> 优先抓 PyPI 项目页 ----
        if "版本" in question:
            m = re.search(r"[A-Za-z][A-Za-z0-9._\-]*", kw)
            pkg = m.group(0).lower() if m else ""
            if pkg:
                result = call_tool("web_fetch", {"url": f"https://pypi.org/project/{pkg}/"})
                _emit("web_fetch", {"url": f"pypi.org/project/{pkg}"}, result)
                m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", result)
                if m:
                    return (f"**{pkg}** 的最新版本是 **{m.group(1)}**。\n"
                            f"来源: https://pypi.org/project/{pkg}/ (无 Key 离线模式)")
            # PyPI 抓取失败则退回搜索摘要找版本号
            result = call_tool("web_search", {"query": f"{pkg or kw} 最新版本 release"})
            _emit("web_search", {"query": kw}, result)
            m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", result)
            if m:
                return f"根据检索结果, {pkg or kw} 的版本号为 **{m.group(1)}**。(无 Key 离线模式)"
            return (f"没有从 PyPI 检索到 {pkg or kw!r} 的版本号。"
                    "这是一个检索式离线回答, 配置 LLM API Key 后可获得更完整的回答。")

        # ---- 类型 2: 官网类问题 -> 搜索后按域名匹配 ----
        if "官网" in question or "主页" in question or has_url_hint:
            items = web_search_items(kw)
            _emit("web_search", {"query": kw}, f"{len(items)} 条结果")
            if items:
                core_kw = (re.search(r"[A-Za-z0-9.\-]+", kw) or [None])[0]
                if core_kw:
                    core_kw = core_kw.lower().split(".")[0]
                    for it in items:
                        host = urlparse(it["url"]).netloc.lower()
                        if core_kw and core_kw in host:
                            return (f"**{kw}** 的官方网站是: {it['url']}\n"
                                    f"标题: {it['title']} (无 Key 离线模式)")
                return (f"关于 **{kw}**, 检索到的最相关网页是: {items[0]['url']}\n"
                        f"标题: {items[0]['title']} (无 Key 离线模式)")
            return f"搜索 {kw!r} 无结果, 请稍后重试。"

        # ---- 类型 3: 是什么/介绍类 -> 聚合搜索摘要作答 ----
        items = web_search_items(kw)
        _emit("web_search", {"query": kw}, f"{len(items)} 条结果")
        if not items:
            return (f"搜索 {kw!r} 无结果。\n(无 Key 离线模式, "
                    "配置 LLM API Key 后可对抓取到的网页正文做完整问答)")

        lines = [f"根据多引擎检索结果, 关于 **{kw}**:"]
        seen = set()
        n = 0
        for it in items:
            if not it.get("snippet") or it["url"] in seen:
                continue
            seen.add(it["url"])
            n += 1
            lines.append(f"{n}. {it['snippet']}  ——  来源: {it['url']}")
            if n >= 3:
                break
        if n == 0:
            lines.append(f"最相关网页: {items[0]['url']}")
        lines.append("\n(无 Key 离线模式: 以上为搜索摘要摘取, "
                     "配置 LLM API Key 后可对网页正文做完整问答)")
        return "\n".join(lines)
