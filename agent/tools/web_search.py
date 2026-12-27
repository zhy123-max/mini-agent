# -*- coding: utf-8 -*-
"""多后端搜索融合模块 (本项目的核心亮点之一)

内置多个搜索后端 (按当前网络实测可用性取舍):
  1. tavily    —— Tavily 官方搜索 API (质量最高, 需 key, 额度用尽后进程内自动跳过)
  2. baidu     —— 爬取 www.baidu.com/s 结果页 (中文查询最稳, 带跨进程节流防验证码)
  3. bing_html —— 爬取 Bing 搜索结果页 (纯爬虫实现; 被限流时只按首词返回词典条目)
  4. so360     —— 爬取 360 搜索结果页 (PC 被拦截时自动切移动端 m.so.com)
  5. ddgs / ddg_html —— DuckDuckGo, 保留给可访问外网的环境

融合策略 (fuse_results):
  a) 各后端并发查询, 取每个后端 top_k 条
  b) 相关性校验 (_coverage): 某后端 top 结果与查询几乎无词面重叠(如被限流后返回词典条目)
     则判为答非所问并丢弃, 只保留与查询匹配度达标的后端
  c) 按 URL 归一化去重(去掉 utm 等跟踪参数)
  d) 轮流交错合并(round-robin), 保证各引擎结果公平混排
  e) 对混合结果做简单重排: 标题/摘要与查询词的重叠度 + 多引擎命中加分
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


_BAIDU_GATE_FILE = None


def _baidu_gate_file():
    global _BAIDU_GATE_FILE
    if _BAIDU_GATE_FILE is None:
        import tempfile
        from pathlib import Path
        _BAIDU_GATE_FILE = Path(tempfile.gettempdir()) / "dsh_baidu_gate.json"
    return _BAIDU_GATE_FILE


def _baidu_gate_allow(min_gap: float = 2.5) -> bool:
    """百度反爬很敏感(短时间高频会跳验证码页), 跨进程节流: 保证最小请求间隔 + 冷却期。

    状态写系统临时目录 (只存时间戳, 不含查询词); 冷却中直接跳过百度, 让其它后端顶上。
    """
    import json
    import time
    try:
        p = _baidu_gate_file()
        now = time.time()
        st = {}
        if p.exists():
            st = json.loads(p.read_text(encoding="utf-8") or "{}")
        if now < float(st.get("cool_until") or 0):
            return False
        wait = min_gap - (now - float(st.get("last") or 0))
        if wait > 0:
            time.sleep(min(wait, min_gap))
        st["last"] = time.time()
        p.write_text(json.dumps(st), encoding="utf-8")
        return True
    except Exception:
        return True


def _baidu_gate_cooldown(sec: int = 150):
    import json
    import time
    try:
        p = _baidu_gate_file()
        st = {}
        if p.exists():
            st = json.loads(p.read_text(encoding="utf-8") or "{}")
        st["cool_until"] = time.time() + sec
        p.write_text(json.dumps(st), encoding="utf-8")
    except Exception:
        pass


def _parse_baidu_results(html: str, top_k: int) -> list[dict]:
    """解析百度结果页(桌面/移动通用 c-result 结构)

    标题在 h3; 真实 URL 在结果块 data-log JSON 的 mu 字段(或第一个外链 a[href]);
    摘要取结果块去掉标题后的文本。
    """
    import json as _json
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    blocks = soup.select("div.c-result.result, div.result.c-container, "
                         "div.result-op.c-container")
    for b in blocks:
        h3 = b.find("h3")
        if not h3:
            continue
        title = re.sub(r"\s+", " ", h3.get_text(" ", strip=True)).strip()
        if not title:
            continue
        link = ""
        raw_log = b.get("data-log") or ""
        if raw_log:
            try:
                mu = (_json.loads(raw_log) or {}).get("mu") or ""
                if isinstance(mu, str) and mu.startswith("http"):
                    link = mu
            except Exception:
                link = ""
        if not link:
            for a in b.find_all("a", href=True):
                h = a["href"]
                if h.startswith("http") and "baidu.com" not in urlparse(h).netloc:
                    link = h
                    break
                mu = a.get("data-url") or ""
                if mu.startswith("http") and "baidu.com" not in urlparse(mu).netloc:
                    link = mu
                    break
        if not link.startswith("http"):
            continue
        if "ikan.baidu.com" in link or "baidu.com/from=" in link:
            continue
        sn = (b.select_one(".c-abstract") or b.select_one("[class*='summary-text']")
              or b.select_one("[class*='content-right']") or h3.parent)
        snip = _clean_snippet(sn.get_text(" ", strip=True)) if sn else ""
        if title and snip.startswith(title):
            snip = snip[len(title):].strip()
        snip = re.sub(r"\s+", " ", snip).strip()[:300]
        key = _normalize_url(link)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title, "url": link, "snippet": snip,
                    "backend": "baidu"})
        if len(out) >= top_k:
            break
    return out


_ANDROID_UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")


def _search_baidu(query: str, top_k: int, sess=None) -> list[dict]:
    """后端: 百度搜索 (爬取百度结果页, 使用 Android 手机 UA)

    国内网络最稳的免密钥后端: 中文查询命中率高, 覆盖新闻/百科/知乎/微博/博客。
    实测: 桌面 Chrome/Firefox UA 会被跳到 ds_svcp 静态壳页(0 结果);
    Android 手机 UA 返回完整结果页(含 data-log.mu 真实 URL)。
    PC 端被验证码拦截时再试 m.baidu.com 移动端; 仍不行则进入冷却期。
    """
    import time as _t
    if not _baidu_gate_allow(3.0):
        return []
    s = sess or requests
    hdr = {"User-Agent": _ANDROID_UA,
           "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
           "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    endpoints = [("https://www.baidu.com/s",
                  {"wd": query, "ie": "utf-8", "rn": str(max(int(top_k), 10))}),
                 ("https://m.baidu.com/s", {"word": query, "ie": "utf-8"})]
    blocked = False
    for i, (url, params) in enumerate(endpoints):
        try:
            resp = s.get(url, params=params, headers=hdr,
                         timeout=config.get("fetch_timeout"))
        except Exception:
            resp = None
        html = resp.text if (resp is not None and resp.status_code == 200) else ""
        bad = (resp is None or not html
               or "wappass" in (resp.url or "") or "tuxing_v2" in (resp.url or "")
               or "安全验证" in html[:4000] or len(html) < 15000)
        if bad:
            blocked = True
            if i == 0:
                _t.sleep(1.2)
            continue
        out = _parse_baidu_results(html, top_k)
        if out:
            return out
    _baidu_gate_cooldown(100 if blocked else 45)
    return []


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
    "baidu": _search_baidu,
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


def _query_units(query: str) -> set:
    """把查询拆成"相关性单元": 英文单词 + 中文二元组 (去掉虚词)"""
    units = set()
    for w in re.findall(r"[a-z0-9][a-z0-9._\-]{1,}", (query or "").lower()):
        if w not in _GATE_STOP:
            units.add(w)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", query or ""):
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in _GATE_STOP:
                units.add(bg)
    return units


_GATE_STOP = {
    "的", "了", "和", "是", "在", "与", "及", "对", "为", "中", "上", "下", "吗", "呢",
    "什么", "怎么", "如何", "哪些", "哪个", "多少", "为什么", "是否", "以及", "关于",
    "the", "of", "and", "in", "to", "a", "an", "for", "on", "is", "are", "was", "were",
    "with", "by", "at", "from", "as", "or", "that", "this", "be", "it", "its", "which",
    "what", "who", "when", "where", "how", "why", "did", "does", "do", "has", "have",
}


_GATE_MIN = 0.22   # 平均覆盖率低于此值视为"答非所问"的后端


def _coverage(results: list[dict], units: set) -> float:
    """一组搜索结果与查询的字符重叠覆盖率 (取前 5 条平均)

    典型场景: 搜索引擎被限流时只按查询第一个词返回词典/百科条目 (如问纪录片却返回
    "European 是什么意思"), 覆盖率会低到 0.1 左右; 正常命中的结果通常 0.3 以上。
    """
    if not units or not results:
        return 1.0
    covs = []
    for it in results[:5]:
        text = (it.get("title", "") + " " + it.get("snippet", "") + " "
                + it.get("url", "")).lower()
        covs.append(sum(1 for u in units if u in text) / len(units))
    return sum(covs) / len(covs)


def _gate_relevant(results: list[dict], units: set, threshold: float = _GATE_MIN) -> list[dict]:
    """单后端结果过滤 (覆盖率不达标则整体丢弃)"""
    return results if _coverage(results, units) >= threshold else []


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
        elif tag == "baidu":
            # 百度对高频请求会跳验证码: 只跑直连一次, 靠 _baidu_gate_allow 跨进程节流
            jobs.append((f"{tag}@direct", fn, q, _get_session(False)))
        else:
            jobs.append((f"{tag}@direct", fn, q, _get_session(False)))
            jobs.append((f"{tag}@proxy", fn, q, _get_session(True)))

    # 并发执行; 10s 截止, 已有≥2个后端结果且过 4s 提前返回
    # (但 Tavily 还在跑时多等一会儿: 它的结果质量最高, 通常 1~2.5s 就回,
    #  只因偶尔慢一点就被提前返回截掉, 会明显拉低检索质量)
    used, all_results = set(), []
    pool = cf.ThreadPoolExecutor(max_workers=max(len(jobs), 4))
    futs = {pool.submit(fn, q, top_k, sess): (label, q)
            for label, fn, q, sess in jobs}
    deadline = time.time() + 10
    fast_exit = time.time() + 4
    tavily_wait = time.time() + 7
    baidu_wait = time.time() + 7
    pending = set(futs)
    units_cache = {}
    scored = []          # (覆盖率, 后端名, 结果列表)
    good = set()         # 覆盖率已达到可用门槛的后端
    while pending and time.time() < deadline:
        done, pending = cf.wait(pending, timeout=1.5,
                                return_when=cf.FIRST_COMPLETED)
        for f in done:
            try:
                r = f.result(timeout=1)
            except Exception:
                r = []
            label, q = futs[f]
            if not r:
                continue
            units = units_cache.setdefault(q, _query_units(q))
            cov = _coverage(r, units)
            bname = label.split("@")[0]
            scored.append((cov, bname, r))
            if cov >= _GATE_MIN or (bname == "baidu" and len(r) >= 2 and cov >= 0.15):
                good.add(bname)
        # 已有达标后端(或已收到多路结果)且过了 4s: 提前返回
        # (Tavily/百度还在跑时多等一会儿: 它们的结果质量最高;
        #  百度受跨进程节流 sleep 影响, 常在 4s 后才返回)
        if (good or len(scored) >= 2) and time.time() > fast_exit:
            tav_pending = any(futs[f][0].split("@")[0] == "tavily" for f in pending)
            bd_pending = any(futs[f][0].split("@")[0] == "baidu" for f in pending)
            if ((not tav_pending or time.time() > tavily_wait)
                    and (not bd_pending or time.time() > baidu_wait)):
                break
    pool.shutdown(wait=False, cancel_futures=True)

    # 结果相关性校验: 只保留与查询词面重叠达标的后端 (相对最佳后端 55% 以上);
    # 若全部不达标, 保留相对最好的一个 (除非连它也完全是答非所问) —— 好过直接报"无结果"
    if scored:
        best = max(x[0] for x in scored)
        keep_min = max(_GATE_MIN, best * 0.55)
        kept = {}
        for cov, name, r in scored:
            # 百度结果按实测最稳定可靠, 不因词面覆盖率偏低被误杀(至少 2 条即保留)
            trust = (name == "baidu" and len(r) >= 2 and cov >= 0.15)
            if (cov >= keep_min or trust) and len(r) > len(kept.get(name, [])):
                kept[name] = r
        if not kept and best >= 0.14:
            cov, name, r = max(scored, key=lambda x: x[0])
            kept[name] = r
        for name, r in kept.items():
            used.add(name)
            all_results.append(r)

    fused = fuse_results(all_results, query)[: top_k * 2]
    for it in fused:
        it["_backends_used"] = sorted(used)
    return fused


def web_search(query: str, top_k: int | None = None) -> str:
    """多后端融合搜索, 返回格式化文本(供 Agent 工具/CLI 使用)"""
    fused = web_search_items(query, top_k)

    if not fused:
        return (f"搜索 [{query}] 无结果 (所有后端均失败或被判为答非所问)\n"
                "(提示: 换更简短的关键词再搜; 若知道目标机构/网站的域名, 直接 "
                "web_fetch 打开它的首页 —— 输出开头会列出站内搜索表单与参数, "
                "可据此构造站内搜索 URL; 也可用 site:域名 限定搜索)")

    used = fused[0].get("_backends_used", [])
    lines = [f"搜索 [{query}] 共 {len(fused)} 条 (后端融合: {', '.join(used)})"]
    for i, it in enumerate(fused, 1):
        lines.append(f"{i}. {it['title']}")
        lines.append(f"   链接: {it['url']}")
        if it["snippet"]:
            lines.append(f"   摘要: {it['snippet'][:150]}")
    try:
        cov = _coverage(fused, _query_units(query))
        if cov < 0.3 and len(fused) <= 8:
            lines.append("(提示: 以上结果与查询的匹配度偏低, 若没有直接相关的条目, "
                         "建议换更具体的关键词(去掉过泛的词/换同义表述)再搜一次, "
                         "或直接读取其中看起来最相关的链接; 若知道目标机构/网站的域名, "
                         "可直接 web_fetch 打开官网首页, 输出开头会列出站内搜索表单)")
    except Exception:
        pass
    return "\n".join(lines)
