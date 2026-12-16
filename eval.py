# -*- coding: utf-8 -*-
"""mini-agent 自动评测器 (harness 式检查)

用法:
  python eval.py                # 跑全部题库, 输出 docs/eval_report.md
  python eval.py --cat S        # 只跑某一类: S搜索 F抓取 C爬虫 D融合 Q问答

每道题 = 一个问题 + 一个自动判分器(checker)。
准确率 = 判对题数 / 总题数, 目标 >= 90%。
"""
import re
import sys
import time

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from agent.core import Agent
from agent.tools import crawler, web_fetch
from agent.tools.web_search import web_search_items

# ---------------------------------------------------------------- 题库
# (编号, 类别, 问题/指令, 执行函数, 判分器)

def _run_search(q):
    return web_search_items(q)

def _run_search_text(q):
    """与 CLI /search 一致的文本输出"""
    from agent.tools.web_search import web_search
    return web_search(q)

def _run_fetch(url):
    return web_fetch.fetch_markdown(url)

def _run_crawl(url):
    return crawler.crawl_site(url)

def _run_qa(agent, q):
    return agent.chat(q)

QS = []

def add(qid, cat, question, runner, checker, expect):
    QS.append(dict(id=qid, cat=cat, question=question, runner=runner,
                   checker=checker, expect=expect))

# ---- S 搜索相关性与格式 ----
add("S1", "S", '搜索: Python requests documentation',
    lambda: _run_search("Python requests documentation"),
    lambda r: any("requests" in it["url"].lower() and
                  any(d in it["url"].lower() for d in ("pypi.org", "docs.python", "readthedocs"))
                  for it in r),
    "结果中含 requests 官方文档/PyPI 链接")

add("S2", "S", '搜索: 菜鸟教程 Docker',
    lambda: _run_search("菜鸟教程 Docker"),
    lambda r: any("runoob.com" in it["url"] for it in r),
    "结果中含 runoob.com")

add("S3", "S", '搜索: GitHub',
    lambda: _run_search("GitHub"),
    lambda r: any("github.com" in it["url"] for it in r),
    "结果中含 github.com")

add("S4", "S", '搜索: docker tutorial (结果数>=3)',
    lambda: _run_search("docker tutorial"),
    lambda r: len(r) >= 3,
    "至少返回 3 条结果")

add("S5", "S", '搜索: books.toscrape.com',
    lambda: _run_search("books.toscrape.com"),
    lambda r: any("books.toscrape.com" in it["url"] for it in r),
    "结果命中目标站点")

# ---- D 融合与去重 ----
add("D1", "D", '融合: docker tutorial 文本输出含后端融合标记',
    lambda: _run_search_text("docker tutorial"),
    lambda r: "后端融合" in r,
    "输出标注融合后端")

add("D2", "D", '去重: docker tutorial 结果 URL 无重复',
    lambda: _run_search("docker tutorial"),
    lambda r: len(set(it["url"].rstrip("/").lower() for it in r)) == len(r),
    "所有结果 URL 互不相同")

add("D3", "D", '去重: python 官网 结果 URL 无重复',
    lambda: _run_search("python 官网"),
    lambda r: len(set(it["url"].rstrip("/").lower() for it in r)) == len(r),
    "所有结果 URL 互不相同")

# ---- F 抓取 ----
add("F1", "F", '抓取: https://example.com',
    lambda: _run_fetch("https://example.com"),
    lambda r: "Example Domain" in r,
    "正文含 Example Domain")

add("F2", "F", '抓取: https://www.python.org',
    lambda: _run_fetch("https://www.python.org"),
    lambda r: "python" in r.lower() and ("download" in r.lower() or "docs" in r.lower()),
    "提取到 Python 官网正文/导航")

add("F3", "F", '抓取: 菜鸟教程 Docker 教程页',
    lambda: _run_fetch("https://www.runoob.com/docker/docker-tutorial.html"),
    lambda r: "docker" in r.lower() and len(r) > 500,
    "抓到 Docker 教程正文(>500字符)")

add("F4", "F", '抓取: 非法链接 abc (应优雅报错)',
    lambda: _run_fetch("abc"),
    lambda r: r.startswith("错误") or "错误" in r[:20],
    "返回错误提示而非崩溃")

add("F5", "F", '抓取: https://books.toscrape.com',
    lambda: _run_fetch("https://books.toscrape.com"),
    lambda r: "scrape" in r.lower() and len(r) > 300,
    "抓到 Books to Scrape 沙箱站正文")

add("F6", "F", '抓取: https://pypi.org/project/requests/',
    lambda: _run_fetch("https://pypi.org/project/requests/"),
    lambda r: "requests" in r.lower() and re.search(r"\d+\.\d+", r) is not None,
    "抓到 requests 项目页且含版本号")

# ---- C 爬虫 ----
add("C1", "C", '爬虫: books.toscrape.com (8页上限)',
    lambda: _run_crawl("https://books.toscrape.com"),
    lambda r: "共抓取 8 页" in r,
    "按页数上限抓满 8 页")

add("C2", "C", '爬虫: https://example.com (至少1页)',
    lambda: _run_crawl("https://example.com"),
    lambda r: "Example" in r,
    "抓到 Example 页面")

add("C3", "C", '爬虫: ftp://bad (应优雅报错)',
    lambda: _run_crawl("ftp://bad"),
    lambda r: "错误" in r[:30],
    "返回错误提示而非崩溃")

# ---- Q 问答 (无 Key 检索式降级) ----
_qa_agent = Agent()

add("Q1", "Q", 'requests 最新版本号是多少',
    lambda: _run_qa(_qa_agent, "requests 最新版本号是多少"),
    lambda r: re.search(r"\d+\.\d+(\.\d+)?", r) and "requests" in r.lower(),
    "回答含版本号 x.y(.z) 且提到 requests")

add("Q2", "Q", 'Python 官网是什么',
    lambda: _run_qa(_qa_agent, "Python 官网是什么"),
    lambda r: "python.org" in r.lower(),
    "回答含 python.org")

add("Q3", "Q", 'Docker 是什么',
    lambda: _run_qa(_qa_agent, "Docker 是什么"),
    lambda r: ("容器" in r) or ("container" in r.lower()),
    "回答提到容器概念")

add("Q4", "Q", 'books.toscrape.com 这个网站是干嘛的',
    lambda: _run_qa(_qa_agent, "books.toscrape.com 这个网站是干嘛的"),
    lambda r: ("scrap" in r.lower()) or ("爬" in r) or ("演示" in r),
    "回答说明这是爬虫练习沙箱站")

add("Q5", "Q", 'xxxxxxxxx (无意义词, 应优雅处理)',
    lambda: _run_qa(_qa_agent, "xxxxxxxxx"),
    lambda r: ("无结果" in r) or ("听不懂" in r) or ("没" in r),
    "优雅返回无结果, 不崩溃")

add("Q6", "Q", 'requests 库的官网是什么',
    lambda: _run_qa(_qa_agent, "requests 库的官网是什么"),
    lambda r: ("pypi" in r.lower()) or ("readthedocs" in r.lower()) or ("requests" in r.lower()),
    "回答给出 requests 官方站点")

# ---------------------------------------------------------------- 评测执行

def main():
    only = None
    if "--cat" in sys.argv:
        only = sys.argv[sys.argv.index("--cat") + 1].upper()
    todo = [q for q in QS if not only or q["cat"] == only]

    print(f"共 {len(todo)} 道题, 开始评测...\n")
    rows, correct = [], 0
    for q in todo:
        t0 = time.time()
        try:
            got = q["runner"]()
            ok = False
            err = ""
            try:
                ok = bool(q["checker"](got))
            except Exception as e:
                err = f"判分异常: {e}"
        except Exception as e:
            got, ok, err = f"(执行异常) {e}", False, ""
        dt = time.time() - t0
        got_str = str(got)[:120].replace("\n", " ")
        rows.append((q["id"], q["cat"], q["question"], q["expect"],
                     got_str, "✔ 正确" if ok else f"✘ 错误 {err}", dt))
        correct += ok
        print(f"{q['id']:4} {'✔' if ok else '✘'} {q['question'][:40]}  ({dt:.1f}s)")

    acc = correct / len(todo) * 100
    print(f"\n准确率: {correct}/{len(todo)} = {acc:.0f}%  (目标 >= 90%)")

    # 生成 Markdown 报告
    md = ["# mini-agent 自动评测报告\n",
          f"- 评测时间: {time.strftime('%Y-%m-%d %H:%M')}",
          f"- 题目总数: {len(todo)}  |  判对: {correct}  |  **准确率: {acc:.0f}%** (目标 ≥90%)\n",
          "| 编号 | 类别 | 问题 | 期望 | 实际输出(截取) | 判定 |",
          "|---|---|---|---|---|---|"]
    for rid, cat, question, expect, got, verdict, dt in rows:
        md.append(f"| {rid} | {cat} | {question[:28]} | {expect} | {got[:60]} | {verdict} |")
    wrong = [r for r in rows if "✘" in r[5]]
    if wrong:
        md.append("\n## 错题分析\n")
        for rid, cat, question, expect, got, verdict, dt in wrong:
            md.append(f"- **{rid}** {question}: 期望「{expect}」, 实际「{got}」")
    else:
        md.append("\n## 结论\n\n全部题目通过 ✅")

    import pathlib
    out = pathlib.Path(__file__).parent / "docs" / "eval_report.md"
    out.write_text("\n".join(md), encoding="utf-8")
    print(f"报告已写入 {out}")
    return 0 if acc >= 90 else 1


if __name__ == "__main__":
    sys.exit(main())
