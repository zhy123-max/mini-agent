# -*- coding: utf-8 -*-
"""crawl_list: 列表页翻页统计 (针对官网/栏目"某时间段内共发布多少条"类问题)

传统 CMS(如 webplus/苏迪)的列表页通常形如:
    .../list.htm, .../list2.htm, .../list3.htm ...
每条记录自带日期(20xx-xx-xx)。本工具自动翻页, 抽取 (日期, 标题),
按 [start, end] 过滤计数并返回清单。
"""
import re
import time

import requests
from bs4 import BeautifulSoup

import config

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_DATE = re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})")
_ISO = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


def _iso(y, m, d):
    return f"{y}-{int(m):02d}-{int(d):02d}"


def _page_urls(url):
    """生成翻页 URL 序列: 优先 .htm -> 2.htm, 3.htm; 否则原样单页"""
    m = re.match(r"^(.*?)(\d*)\.htm$", url)
    if not m:
        return [url]
    head = m.group(1)
    # 已带数字(如 list2.htm)时按序递增, 否则从 list.htm 起
    yield_idx = [url]
    return [url] + [f"{head}{i}.htm" for i in range(2, 80)]


def _parse_items(html):
    """抽取列表条目: (日期, 标题, 链接)"""
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    seen = set()
    # 1) 通用: 任一包含日期的 li / div 卡片
    for li in soup.find_all(["li", "dd", "tr"]):
        txt = li.get_text(" ", strip=True)
        if len(txt) > 400 or len(txt) < 4:
            continue
        dm = _ISO.search(txt) or _DATE.search(txt)
        if not dm:
            continue
        ds = dm.group(1) if dm.re.pattern == _ISO.pattern else _iso(*dm.groups())
        a = li.find("a", href=True)
        title = (a.get("title") or a.get_text(" ", strip=True)) if a else txt[:60]
        href = a["href"] if a else ""
        key = (ds, title[:40], href)
        if key in seen:
            continue
        seen.add(key)
        rows.append((ds, title.strip(), href))
    return rows


def crawl_list(url: str, start: str = "", end: str = "", max_pages: int = 60,
               kw: str = "") -> str:
    """翻页抓取一个列表栏目, 统计 [start, end] 区间内条目数

    url: 栏目列表页首页 URL (如 http://xxx.edu.cn/cs/22291/list.htm)
    start/end: YYYY-MM-DD (可只给 start)
    kw: 可选, 只统计标题包含该关键词的条目
    """
    if not re.match(r"^https?://", url or ""):
        return "错误: 需要一个完整 http(s) 列表页链接"
    try:
        import datetime as _dt
        start = start.strip()
        end = end.strip()
        if start and re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$", start):
            y, m, d = re.split(r"[-/]", start)
            start = _iso(y, m, d)
        if end and re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$", end):
            y, m, d = re.split(r"[-/]", end)
            end = _iso(y, m, d)
    except Exception:
        pass

    sess = requests.Session()
    sess.trust_env = False
    sess.headers.update({"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    all_items, seen_key = [], set()
    urls = list(_page_urls(url))
    pages_ok = 0
    stop_reason = "达到最大页数"
    for idx, u in enumerate(urls[:max_pages]):
        try:
            r = sess.get(u, timeout=config.get("fetch_timeout") or 10)
        except Exception:
            stop_reason = f"第{idx+1}页抓取失败, 停止"
            break
        if r.status_code != 200 or not r.text:
            stop_reason = f"第{idx+1}页HTTP {r.status_code}, 停止"
            break
        r.encoding = r.apparent_encoding or "utf-8"
        items = _parse_items(r.text)
        new = []
        for it in items:
            k = (it[0], it[1][:30], it[2])
            if k not in seen_key:
                seen_key.add(k)
                new.append(it)
        if not new and idx > 0:      # 分页见底(无新内容)
            stop_reason = f"第{idx+1}页无新条目, 停止"
            break
        all_items.extend(new)
        pages_ok += 1
        if start and new:
            oldest = min(x[0] for x in new)
            if oldest < start[:8] + "01" and oldest < start:
                stop_reason = f"第{idx+1}页已早于起始日期({oldest}), 停止"
                break
        time.sleep(0.05)

    # 去重(同一天同一标题只算一次)
    uniq = []
    seen2 = set()
    for it in all_items:
        k = (it[0], re.sub(r"\s+", "", it[1])[:50])
        if k in seen2:
            continue
        seen2.add(k)
        uniq.append(it)

    def in_range(ds):
        if start and ds < start:
            return False
        if end and ds > end:
            return False
        return True

    sel = [x for x in uniq if in_range(x[0]) and (not kw or kw in x[1])]
    from collections import Counter
    cnt = Counter(x[0][:7] for x in sel)
    lines = [f"列表统计 {url}",
             f"翻页 {pages_ok} 页(共抓到 {len(uniq)} 条, {stop_reason})",
             f"区间 {start or '-∞'} ~ {end or '+∞'}{(' 标题含[' + kw + ']') if kw else ''}: 共 {len(sel)} 条"]
    if cnt:
        lines.append("月份分布: " + ", ".join(f"{k}: {cnt[k]}条" for k in sorted(cnt)))
    for ds, ti, href in sel[:40]:
        lines.append(f"- {ds} {ti[:70]} {href[:90]}")
    if len(sel) > 40:
        lines.append(f"... 其余 {len(sel)-40} 条略")
    lines.append("提示: 列表上的日期是发布日期; 要报告/活动/通知的实际日期需打开对应链接看正文")
    return "\n".join(lines)
