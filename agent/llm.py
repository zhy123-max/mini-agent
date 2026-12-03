# -*- coding: utf-8 -*-
"""OpenAI 兼容 LLM 客户端(纯 requests 实现, 不依赖 openai SDK)

兼容: DeepSeek 官方 API / agent2api 反代 / OneAPI / NewAPI 等任意 OpenAI 协议中转
只需配置 llm_base_url + llm_api_key + llm_model 即可。
"""
import json

import requests

import config


class LLMError(Exception):
    pass


def chat(messages: list, tools: list | None = None) -> dict:
    """调用 /chat/completions, 返回原始响应 JSON。

    messages: [{"role": ..., "content": ...}, ...]
    tools:    OpenAI function-calling 格式的工具 schema 列表
    返回:     API 响应中的 choices[0] (含 message / finish_reason)
    """
    payload = {
        "model": config.get("llm_model"),
        "messages": messages,
        "temperature": 0.3,
    }
    if tools:
        payload["tools"] = tools

    base = config.get("llm_base_url").rstrip("/")
    # 兼容用户把 base_url 写到 /chat/completions 为止的情况
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"

    headers = {
        "Authorization": f"Bearer {config.get('llm_api_key')}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.post(
            url, json=payload, headers=headers, timeout=120
        )
    except requests.RequestException as e:
        raise LLMError(f"请求 LLM 失败: {e}") from e

    if resp.status_code != 200:
        raise LLMError(
            f"LLM 返回 {resp.status_code}: {resp.text[:500]}"
        )

    data = resp.json()
    try:
        choice = data["choices"][0]
    except (KeyError, IndexError):
        raise LLMError(f"LLM 响应格式异常: {json.dumps(data)[:500]}")
    return choice


def extract_tool_calls(choice: dict) -> list[dict]:
    """从响应中提取工具调用列表(可能为空)"""
    msg = choice.get("message", {})
    return msg.get("tool_calls") or []


def extract_text(choice: dict) -> str:
    """从响应中提取文本回复"""
    return (choice.get("message") or {}).get("content") or ""
