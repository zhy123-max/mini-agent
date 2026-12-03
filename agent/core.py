# -*- coding: utf-8 -*-
"""Agent 核心循环 (harness): 观察 -> LLM 决策 -> 调用工具 -> 把结果喂回 LLM -> 循环

流程图:
  用户提问 -> [LLM 思考] -> 需要工具? -> 是: 执行工具 -> 结果拼回消息 -> 再进 LLM
                                    -> 否: 输出最终回答
为防止失控, 最多循环 max_tool_rounds 轮。
"""
import json

import config
from agent import llm
from agent.tools.registry import TOOLS_SCHEMA, call_tool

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
            return (
                "未配置 LLM API Key, 聊天模式不可用。\n"
                "请设置环境变量 LLM_API_KEY (或编辑 config.json), 也可使用 agent2api 反代。\n"
                "在此期间你仍可直接使用直连命令: /search <词> / /fetch <url> / /crawl <url>"
            )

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
