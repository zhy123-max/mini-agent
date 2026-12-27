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

# 跑分环境: 平台代理与直连两路竞速, 会话复用
_SESSIONS: dict[str, requests.Session] = {}


def _get_session(proxy: bool) -> requests.Session:
    """proxy=False 直连会话(忽略环境代理); True 继承环境代理(平台检查代理)"""
    key = "proxy" if proxy else "direct"
    if key not in _SESSIONS:
        s = requests.Session()
        s.trust_env = proxy  # False -> 完全无视环境代理, True -> 继承 HTTP(S)_PROXY
        s.headers.update(_HEADERS)
        # 临时 CA (跑分平台可能注入 MITM 证书)
        for k in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "CURL_CA_BUNDLE"):
            import os
            v = os.environ.get(k)
            if v and os.path.isfile(v):
                s.verify = v
                break
        _SESSIONS[key] = s
    return _SESSIONS[key]

# ---------------------------------------------------------------- 后端实现

def _search_ddgs(query: str, top_k: int, sess=None) -> list[dict]:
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


def _search_ddg_html(query: str, top_k: int, sess=None) -> list[dict]:
    """后端 2: 爬取 DuckDuckGo HTML 版结果页 (不依赖任何搜索库)"""
    url = "https://html.duckduckgo.com/html/"
    try:
        resp = (sess or requests).post(url, data={"q": query},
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
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "ddg_html"})
        return out[:top_k]
    except Exception:
        return []


def _clean_snippet(s: str) -> str:
    """清理搜索引擎摘要里的噪声 (日期前缀/阅读更多/多余空白)"""
    s = re.sub(r"\s+", " ", s or "")
    s = re.sub(r"^[\d]{4}年[\d]{1,2}月[\d]{1,2}日\s*·\s*", "", s)
    return s.replace("阅读更多", "").replace("…", "").strip()


def _search_bing_html(query: str, top_k: int, sess=None) -> list[dict]:
    """后端 3: 爬取 Bing 搜索结果页 (不依赖任何搜索库)"""
    url = "https://www.bing.com/search?" + urlencode({"q": query, "setmkt": "zh-CN"})
    try:
        resp = (sess or requests).get(url, timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a")
            if not a or not a.get("href"):
                continue
            link = a["href"]
            # 过滤 Bing 广告/跳转链接 (bing.com/ck/a), 并尝试解出真实 URL
            if "bing.com/ck/a" in link:
                real = _decode_bing_redirect(link)
                if not real:
                    continue
                link = real
            sn = li.select_one(".b_caption p") or li.select_one("p")
            out.append({"title": a.get_text(strip=True), "url": link,
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "bing_html"})
        return out[:top_k]
    except Exception:
        return []


def _decode_bing_redirect(link: str) -> str:
    """解码 Bing /ck/a 跳转链接里的真实 URL (u=a1<base64url>)"""
    try:
        m = re.search(r"[?&]u=a1([^&]+)", link)
        if not m:
            return ""
        b64 = m.group(1).replace("-", "+").replace("_", "/")
        b64 += "=" * (-len(b64) % 4)
        import base64
        return base64.b64decode(b64).decode("utf-8", "ignore")
    except Exception:
        return ""


_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")


def _search_360_m(query: str, top_k: int, sess=None) -> list[dict]:
    """后端: 360搜索移动端 (m.so.com)

    PC 端(www.so.com) 在纯 IP 访问时容易被判"访问异常"返回 0 结果,
    而 m.so.com 走另一套网关, 通常仍可用 —— 作为 PC 端无结果时的自动兜底。
    """
    s = sess or requests
    try:
        hdr = {"User-Agent": _MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
        resp = s.get("https://m.so.com/s", params={"q": query},
                     headers=hdr, timeout=config.get("fetch_timeout"))
        if "访问异常" in resp.text[:3000]:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for item in soup.select("div.res-list, li.res-list"):
            h = item.select_one("h3.res-title, h3 a")
            if not h:
                continue
            url = (item.get("data-pcurl") or "").strip()
            if not url.startswith("http"):
                link = item.select_one("a.alink[href]")
                url = link["href"] if link else ""
            if not url.startswith("http"):
                continue
            sn = item.select_one("p.g-main, .g-main.summary, p")
            out.append({"title": h.get_text(" ", strip=True),
                        "url": url,
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "so360m"})
            if len(out) >= top_k:
                break
        return out
    except Exception:
        return []


def _search_360(query: str, top_k: int, sess=None) -> list[dict]:
    """后端: 360搜索 (国内可达, 对知乎/中文内容收录好)"""
    s = sess or requests
    url = "https://www.so.com/s"
    out = []
    try:
        resp = s.get(url, params={"q": query}, timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        for item in soup.select("li.res-list"):
            a = item.select_one("h3 a")
            if not a or not a.get("href"):
                continue
            sn = item.select_one(".res-desc, .res-rich, p, span")
            out.append({"title": a.get_text(strip=True),
                        "url": a["href"],
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "so360"})
            if len(out) >= top_k:
                break
    except Exception:
        out = []
    # PC 端被反爬拦截(0 结果)时自动切移动端
    if not out:
        return _search_360_m(query, top_k, sess)
    return out


_TAVILY_SESS = None


def _tavily_log(msg: str):
    """诊断日志(系统临时目录, 只记状态/异常, 不含 key 与查询词)"""
    try:
        import tempfile
        import time as _t
        from pathlib import Path as _P
        p = _P(tempfile.gettempdir()) / "dsh_tavily.log"
        with open(p, "a", encoding="utf-8") as f:
            f.write(_t.strftime("%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def _get_tavily_session() -> requests.Session:
    """Tavily 专用直连会话: 不受平台注入的代理/临时 CA 影响"""
    global _TAVILY_SESS
    if _TAVILY_SESS is None:
        s = requests.Session()
        s.trust_env = False
        s.headers.update(_HEADERS)
        _TAVILY_SESS = s
    return _TAVILY_SESS


_TAVILY_QUOTA_DEAD = False   # 本进程内 Tavily 额度耗尽(432/433)后不再重复请求


def _search_tavily(query: str, top_k: int, sess=None) -> list[dict]:
    """后端: Tavily 官方搜索 API (POST https://api.tavily.com/search)
    需要 config.tavily_api_key 或环境变量 TAVILY_API_KEY, 未配置时静默跳过"""
    global _TAVILY_QUOTA_DEAD
    import time
    key = (config.get("tavily_api_key") or "").strip()
    if not key or _TAVILY_QUOTA_DEAD:
        return []
    payload = {
        "query": query,
        "max_results": max(int(top_k), 5),
        "search_depth": config.get("tavily_search_depth") or "basic",
        "include_answer": False,
        "include_raw_content": False,
    }
    url = "https://api.tavily.com/search"
    hdrs = {"Authorization": f"Bearer {key}",
            "Content-Type": "application/json"}
    # 连接 5s / 读取 10s: Tavily 正常 0.8~2.5s 返回; 连接超时由外层搜索窗口(10s)兜底
    timeout = (5, 10)
    t0 = time.time()
    r = None
    errs = []
    # 依次尝试: 专用直连会话(系统根证书) -> 平台会话(环境代理/临时 CA)
    attempts = [_get_tavily_session()]
    try:
        envs = _get_session(True)
        if envs is not attempts[0]:
            attempts.append(envs)
    except Exception:
        pass
    for s in attempts:
        try:
            r = s.post(url, json=payload, headers=hdrs, timeout=timeout)
            errs.append(f"status={r.status_code}")
            if r.status_code == 200:
                break
        except Exception as e:
            errs.append(f"{type(e).__name__}:{str(e)[:100]}")
            r = None
    dt = time.time() - t0
    if r is not None and r.status_code in (432, 433):
        _TAVILY_QUOTA_DEAD = True
        _tavily_log(f"{dt:.1f}s QUOTA {r.status_code} 额度耗尽, 本进程后续跳过 Tavily")
    if r is None or r.status_code != 200:
        _tavily_log(f"{dt:.1f}s FAIL {' | '.join(errs)}")
        return []
    try:
        data = r.json()
    except Exception as e:
        _tavily_log(f"{dt:.1f}s BADJSON {type(e).__name__}: {e}")
        return []
    out = []
    for it in data.get("results") or []:
        url_i = (it.get("url") or "").strip()
        if not url_i.startswith("http"):
            continue
        out.append({
            "title": (it.get("title") or "").strip(),
            "url": url_i,
            "snippet": _clean_snippet(it.get("content") or "")[:400],
            "score": it.get("score"),
            "backend": "tavily",
        })
        if len(out) >= top_k:
            break
    _tavily_log(f"{dt:.1f}s OK n={len(out)} ({' | '.join(errs)})")
    return out


_BACKENDS = {
    "tavily": _search_tavily,
    "ddgs": _search_ddgs,
    "ddg_html": _search_ddg_html,
    "bing_html": _search_bing_html,
    "so360": _search_360,
}

# 文档类查询触发词 -> 触发检索增强(query rewriting)
_DOC_HINTS = ("documentation", "docs", "官方文档", "文档")
_DOC_STOP = {"python", "library", "lib", "docs", "documentation", "api",
             "tutorial", "guide", "package", "module", "the", "of", "for", "and"}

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

    # 2) 简单重排: 查询词重叠度 + 多引擎命中加分 + URL 命中加分
    tokens = set(re.findall(r"\w+", query.lower()))
    def score(it: dict) -> float:
        text = (it["title"] + " " + it["snippet"]).lower()
        overlap = sum(1 for t in tokens if t in text) / max(len(tokens), 1)
        url_hit = sum(1 for t in tokens if t in it["url"].lower())
        return overlap * 2 + it["engines"] * 1.5 + url_hit * 1.0

    merged.sort(key=score, reverse=True)
    return merged


# ---------------------------------------------------------------- 对外入口

def web_search_items(query: str, top_k: int | None = None) -> list[dict]:
    """多后端融合搜索, 返回结构化结果列表 (问答/评测使用)

    每个支持会话的后端同时跑 直连 + 环境代理 两路 (跑分平台需走检查代理,
    本地网络可能直连更快), 谁先返回结果用谁, 全部合并去重融合。
    """
    import time

    top_k = top_k or config.get("search_top_k")
    backends = [b for b in config.get("search_backends") if b in _BACKENDS]
    base_jobs = []  # (backend名, 函数, 实际查询词)
    for b in backends:
        base_jobs.append((b, _BACKENDS[b], query))

    # 检索增强: 文档类查询自动追加改写查询, 帮助命中官方文档/PyPI
    # 包名选择: 取查询中非停用词的第一个英文词
    cands = [t for t in re.findall(r"[A-Za-z][A-Za-z0-9._\-]{2,}", query)
             if t.lower() not in _DOC_STOP]
    if cands and any(h in query.lower() for h in _DOC_HINTS):
        pkg = cands[0]
        base_jobs.append(("rewrite", _search_bing_html, f"{pkg} python library docs"))

    # 检索增强: 网络梗/理论/流行语类查询, 引擎分词会拆散新词,
    # 自动生成 "X理论" 引号精确匹配变体(取引号内短语或中文词组的子串)
    _SLANG_STOP = ("提出", "出处", "学历", "最早", "这个", "网络", "什么",
                   "意思", "谁说", "背景", "观点", "口号", "毕业", "大学",
                   "来源", "作者", "是谁")
    if any(h in query for h in ("梗", "理论", "出处", "提出者", "教主",
                                "什么意思", "谁提出")):
        quoted = re.findall(r"[\"'“”『』「」]([^\"'“”『』「」]{2,})[\"'“”『』「」]",
                            query)
        phrases = []
        for p in quoted:
            phrases += [w for w in p.split() if len(w) >= 2]
        if not phrases:
            phrases = [m for m in re.findall(r"[\u4e00-\u9fff]{2,6}", query)
                       if not any(s in m for s in _SLANG_STOP)]
        seen_runs = set()
        for p in phrases[:3]:
            for L in (2, 3):
                for i in range(0, max(len(p) - L + 1, 0)):
                    run = p[i:i + L]
                    if run in seen_runs or any(s in run for s in _SLANG_STOP):
                        continue
                    seen_runs.add(run)
                    if len(seen_runs) <= 6:
                        base_jobs.append(
                            ("rewrite", _search_bing_html, f'"{run}理论"'))
                        base_jobs.append(("rewrite", _search_360, f'"{run}理论"'))

    # 展开为 (标签, 函数, 查询词, 会话) —— ddgs 库走自身 httpx, 只跑直连
    jobs = []
    for tag, fn, q in base_jobs:
        if tag == "ddgs":
            jobs.append((tag, fn, q, None))
        elif tag == "tavily":
            # 付费 API 只跑直连一次(不重复请求烧额度); 直连不可达时 _search_tavily 自行降级
            jobs.append((tag, fn, q, _get_session(False)))
        else:
            jobs.append((f"{tag}@direct", fn, q, _get_session(False)))
            jobs.append((f"{tag}@proxy", fn, q, _get_session(True)))

    # 并发执行; 10s 截止, 已有≥2个后端结果且过 4s 提前返回
    # (但 Tavily 还在跑时多等一会儿: 它的结果质量最高, 通常 1~2.5s 就回,
    #  只因偶尔慢一点就被提前返回截掉, 会明显拉低检索质量)
    used, all_results = set(), []
    pool = cf.ThreadPoolExecutor(max_workers=max(len(jobs), 4))
    futs = {pool.submit(fn, q, top_k, sess): label
            for label, fn, q, sess in jobs}
    deadline = time.time() + 10
    fast_exit = time.time() + 4
    tavily_wait = time.time() + 7
    pending = set(futs)
    while pending and time.time() < deadline:
        done, pending = cf.wait(pending, timeout=1.5,
                                return_when=cf.FIRST_COMPLETED)
        for f in done:
            try:
                r = f.result(timeout=1)
            except Exception:
                r = []
            if r:
                used.add(futs[f].split("@")[0])
                all_results.append(r)
        if len(used) >= 2 and time.time() > fast_exit:
            tav_pending = any(futs[f] == "tavily" for f in pending)
            if not tav_pending or time.time() > tavily_wait:
                break  # 不再等挂起/限流的后端
    pool.shutdown(wait=False, cancel_futures=True)

    fused = fuse_results(all_results, query)[: top_k * 2]
    for it in fused:
        it["_backends_used"] = sorted(used)
    return fused


def web_search(query: str, top_k: int | None = None) -> str:
    """多后端融合搜索, 返回格式化文本(供 Agent 工具/CLI 使用)"""
    fused = web_search_items(query, top_k)

    if not fused:
        return f"搜索 [{query}] 无结果 (所有后端均失败)"

    used = fused[0].get("_backends_used", [])
    lines = [f"搜索 [{query}] 共 {len(fused)} 条 (后端融合: {', '.join(used)})"]
    for i, it in enumerate(fused, 1):
        lines.append(f"{i}. {it['title']}")
        lines.append(f"   链接: {it['url']}")
        if it["snippet"]:
            lines.append(f"   摘要: {it['snippet'][:150]}")
    return "\n".join(lines)
