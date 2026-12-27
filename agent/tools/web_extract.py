# -*- coding: utf-8 -*-
"""web_extract: 通过阅读服务(Tavily Extract)提取网页正文

定位: web_fetch 的补充。部分站点是 JS 壳页、强反爬或有地区访问限制,
直接抓 HTML 拿不到正文; 阅读服务在云端渲染后返回 Markdown 正文。
属于通用网页阅读能力, 不针对任何特定站点做特判。
"""
import re

import requests

import config

_ENDPOINT = "https://api.tavily.com/extract"
_MAX_URLS = 4
_MAX_CHARS = 30000


def _split_urls(urls) -> list[str]:
    if isinstance(urls, str):
        cand = re.split(r"[\s,，;；]+", urls)
    elif isinstance(urls, (list, tuple)):
        cand = [str(u) for u in urls]
    else:
        cand = []
    out = []
    for u in cand:
        u = (u or "").strip().strip("<>\"'")
        if re.match(r"^https?://", u) and u not in out:
            out.append(u)
    return out[:_MAX_URLS]


def extract(url: str = "", max_chars: int | None = None) -> str:
    """提取一个或多个 URL 的正文 Markdown; 失败返回说明文本"""
    urls = _split_urls(url)
    if not urls:
        return "web_extract 需要至少一个 http(s) 链接"
    key = (config.get("tavily_api_key") or "").strip()
    if not key:
        return "web_extract 失败: 未配置阅读服务密钥"
    max_chars = int(max_chars or _MAX_CHARS)
    blocks: list[str] = []
    for u in urls:
        body, err = _extract_one(u, key)
        if body:
            blocks.append(f"[阅读服务正文] {u}\n{body[:max_chars]}")
        else:
            blocks.append(f"[阅读服务] {u} 提取失败: {err}")
    return "\n\n".join(blocks)


def _extract_one(u: str, key: str) -> tuple[str, str]:
    """对单个 URL 调用阅读服务(advanced 深度优先, 失败/无权限时退回 basic)"""
    s = requests.Session()
    s.trust_env = False       # 独立直连, 不受平台代理/临时 CA 影响
    last = ""
    for depth in ("advanced", "basic"):
        try:
            r = s.post(_ENDPOINT, json={"api_key": key, "urls": [u],
                                        "extract_depth": depth},
                       timeout=(5, 18))
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
            continue
        if r.status_code != 200:
            last = f"HTTP {r.status_code}: {r.text[:160]}"
            if r.status_code in (401, 403, 429, 432, 433):
                break         # 鉴权/额度类错误, 换深度重试没有意义
            continue
        try:
            data = r.json()
        except ValueError:
            last = "响应不是 JSON"
            continue
        for it in data.get("results") or []:
            c = it.get("raw_content") or ""
            if c.strip():
                return c.strip(), ""
        for f in data.get("failed_results") or []:
            last = str(f.get("error") or f)[:200]
        if not last:
            last = "返回内容为空"
    return "", last or "未知错误"
