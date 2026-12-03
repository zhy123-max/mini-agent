# -*- coding: utf-8 -*-
"""多后端搜索融合模块 (本项目的核心亮点之一)

内置三个搜索后端:
  1. ddgs      —— DuckDuckGo 官方库(轻量 API 方式)
  2. ddg_html  —— 直接爬取 html.duckduckgo.com/html/ 的搜索结果页(纯爬虫实现)
  3. bing_html —— 直接爬取 Bing 搜索结果页(纯爬虫实现)

融合策略 (fuse_results):
  a) 各后端并发查询, 取每个后端 top_k 条
  b) 按 URL 归一化去重(去掉 utm 等跟踪参数)
  c) 轮流交错合并(round-robin), 保证各引擎结果公平混排
  d) 对混合结果做简单重排: 标题/摘要与查询词的重叠度 + 多引擎命中加分
"""
import concurrent.futures as cf
import re
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

import config

_HEADERS = {
    "User-Agent": config.get("user_agent"),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------- 后端实现

def _search_ddgs(query: str, top_k: int) -> list[dict]:
    """后端 1: DuckDuckGo 库 (pip 包 ddgs)"""
    try:
        from ddgs import DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS  # 旧包名兜底
        except ImportError:
            return []
    try:
        raw = DDGS().text(query, max_results=top_k)
        return [
            {"title": r.get("title", ""), "url": r.get("href") or r.get("url", ""),
             "snippet": r.get("body", ""), "backend": "ddgs"}
            for r in raw
        ]
    except Exception:
        return []


def _search_ddg_html(query: str, top_k: int) -> list[dict]:
    """后端 2: 爬取 DuckDuckGo HTML 版结果页 (不依赖任何搜索库)"""
    url = "https://html.duckduckgo.com/html/"
    try:
        resp = requests.post(url, data={"q": query}, headers=_HEADERS,
                             timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for item in soup.select("div.result"):
            a = item.select_one("a.result__a")
            if not a or not a.get("href"):
                continue
            link = a["href"]
            # ddg html 版链接是 //duckduckgo.com/l/?uddg=<真实url> 需要解码
            if "uddg=" in link:
                m = re.search(r"uddg=([^&]+)", link)
                if m:
                    from urllib.parse import unquote
                    link = unquote(m.group(1))
            sn = item.select_one(".result__snippet")
            out.append({"title": a.get_text(strip=True), "url": link,
                        "snippet": sn.get_text(" ", strip=True) if sn else "",
                        "backend": "ddg_html"})
        return out[:top_k]
    except Exception:
        return []


def _search_bing_html(query: str, top_k: int) -> list[dict]:
    """后端 3: 爬取 Bing 搜索结果页 (不依赖任何搜索库)"""
    url = "https://www.bing.com/search?" + urlencode({"q": query, "setmkt": "zh-CN"})
    try:
        resp = requests.get(url, headers=_HEADERS,
                            timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a")
            if not a or not a.get("href"):
                continue
            sn = li.select_one(".b_caption p") or li.select_one("p")
            out.append({"title": a.get_text(strip=True), "url": a["href"],
                        "snippet": sn.get_text(" ", strip=True) if sn else "",
                        "backend": "bing_html"})
        return out[:top_k]
    except Exception:
        return []


_BACKENDS = {
    "ddgs": _search_ddgs,
    "ddg_html": _search_ddg_html,
    "bing_html": _search_bing_html,
}

# ---------------------------------------------------------------- 融合逻辑

_TRACKING_PARAMS = re.compile(r"^(utm_|spm|from|ref|gclid|fbclid)")

def _normalize_url(url: str) -> str:
    """URL 归一化: 小写域名 + 去掉跟踪参数, 用于跨引擎去重"""
    try:
        p = urlparse(url)
        q = [(k, v) for k, v in parse_qs(p.query).items()
             if not _TRACKING_PARAMS.match(k)]
        return urlunparse((p.scheme.lower(), p.netloc.lower(),
                           p.path.rstrip("/") or "/", p.params,
                           urlencode(q, doseq=True), ""))
    except Exception:
        return url


def fuse_results(all_results: list[list[dict]], query: str) -> list[dict]:
    """多引擎融合: 去重 -> 轮流交错合并 -> 关键词重叠重排"""
    # 1) 轮流交错合并 + URL 去重
    seen, merged = set(), []
    max_len = max((len(r) for r in all_results), default=0)
    for i in range(max_len):
        for results in all_results:
            if i < len(results):
                item = results[i]
                key = _normalize_url(item["url"])
                if key in seen or not key.startswith("http"):
                    continue
                seen.add(key)
                item["engines"] = 1
                merged.append(item)

    # 2) 简单重排: 查询词重叠度 + 多引擎命中加分
    tokens = set(re.findall(r"\w+", query.lower()))
    def score(it: dict) -> float:
        text = (it["title"] + " " + it["snippet"]).lower()
        overlap = sum(1 for t in tokens if t in text) / max(len(tokens), 1)
        return overlap * 2 + it["engines"] * 1.5

    merged.sort(key=score, reverse=True)
    return merged


# ---------------------------------------------------------------- 对外入口

def web_search(query: str, top_k: int | None = None) -> str:
    """多后端融合搜索, 返回格式化文本(供 Agent 工具/CLI 使用)"""
    top_k = top_k or config.get("search_top_k")
    backends = [b for b in config.get("search_backends") if b in _BACKENDS]

    # 并发调用各后端, 单个失败不影响整体
    with cf.ThreadPoolExecutor(max_workers=len(backends)) as pool:
        futures = {pool.submit(_BACKENDS[b], query, top_k): b for b in backends}
        all_results = []
        used = []
        for fut in futures:
            try:
                r = fut.result(timeout=25)
            except Exception:
                r = []
            if r:
                used.append(futures[fut])
            all_results.append(r)

    fused = fuse_results(all_results, query)[: top_k * 2]

    if not fused:
        return f"搜索 [{query}] 无结果 (可用后端: {', '.join(used) or '无, 全部失败'})"

    lines = [f"搜索 [{query}] 共 {len(fused)} 条 (后端融合: {', '.join(used)})"]
    for i, it in enumerate(fused, 1):
        lines.append(f"{i}. {it['title']}")
        lines.append(f"   链接: {it['url']}")
        if it["snippet"]:
            lines.append(f"   摘要: {it['snippet'][:150]}")
    return "\n".join(lines)
