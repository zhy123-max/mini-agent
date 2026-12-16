# mini-agent 自动评测报告

- 评测时间: 2026-12-16 21:56
- 题目总数: 23  |  判对: 23  |  **准确率: 100%** (目标 ≥90%)

| 编号 | 类别 | 问题 | 期望 | 实际输出(截取) | 判定 |
|---|---|---|---|---|---|
| S1 | S | 搜索: Python requests document | 结果中含 requests 官方文档/PyPI 链接 | [{'title': 'Pythonrequests模块 | 菜鸟教程', 'url': 'https://www.ru | ✔ 正确 |
| S2 | S | 搜索: 菜鸟教程 Docker | 结果中含 runoob.com | [{'title': 'Docker 教程|菜鸟教程', 'url': 'https://www.runoob.com/ | ✔ 正确 |
| S3 | S | 搜索: GitHub | 结果中含 github.com | [{'title': 'GitHub· Change is constant.GitHubkeeps you ahead | ✔ 正确 |
| S4 | S | 搜索: docker tutorial (结果数>=3) | 至少返回 3 条结果 | [{'title': 'Docker 101 Tutorial', 'url': 'https://www.docker | ✔ 正确 |
| S5 | S | 搜索: books.toscrape.com | 结果命中目标站点 | [{'title': 'scraper-books-toscrape.com- GitHub', 'url': 'htt | ✔ 正确 |
| D1 | D | 融合: docker tutorial 文本输出含后端融 | 输出标注融合后端 | 搜索 [docker tutorial] 共 6 条 (后端融合: bing_html) 1. Docker 101 T | ✔ 正确 |
| D2 | D | 去重: docker tutorial 结果 URL 无 | 所有结果 URL 互不相同 | [{'title': 'Docker 101 Tutorial', 'url': 'https://www.docker | ✔ 正确 |
| D3 | D | 去重: python 官网 结果 URL 无重复 | 所有结果 URL 互不相同 | [{'title': 'Welcome toPython.org', 'url': 'https://www.pytho | ✔ 正确 |
| F1 | F | 抓取: https://example.com | 正文含 Example Domain | 标题: Example Domain URL: https://example.com  This domain is  | ✔ 正确 |
| F2 | F | 抓取: https://www.python.org | 提取到 Python 官网正文/导航 | 标题: Welcome to Python.org URL: https://www.python.org  **Not | ✔ 正确 |
| F3 | F | 抓取: 菜鸟教程 Docker 教程页 | 抓到 Docker 教程正文(>500字符) | 标题: Docker 教程 | 菜鸟教程 URL: https://www.runoob.com/docker/dock | ✔ 正确 |
| F4 | F | 抓取: 非法链接 abc (应优雅报错) | 返回错误提示而非崩溃 | 错误: 仅支持 http/https 链接, 收到的是 'abc' | ✔ 正确 |
| F5 | F | 抓取: https://books.toscrape.c | 抓到 Books to Scrape 沙箱站正文 | 标题: All products | Books to Scrape - Sandbox URL: https://bo | ✔ 正确 |
| F6 | F | 抓取: https://pypi.org/project | 抓到 requests 项目页且含版本号 | 标题: requests · PyPI URL: https://pypi.org/project/requests/  | ✔ 正确 |
| C1 | C | 爬虫: books.toscrape.com (8页上限 | 按页数上限抓满 8 页 | 站点爬取完成: 起点 https://books.toscrape.com | 共抓取 8 页 (深度限制 2, 页数限 | ✔ 正确 |
| C2 | C | 爬虫: https://example.com (至少1 | 抓到 Example 页面 | 站点爬取完成: 起点 https://example.com | 共抓取 1 页 (深度限制 2, 页数限制 8) -  | ✔ 正确 |
| C3 | C | 爬虫: ftp://bad (应优雅报错) | 返回错误提示而非崩溃 | 错误: 仅支持 http/https, 收到 'ftp://bad' | ✔ 正确 |
| Q1 | Q | requests 最新版本号是多少 | 回答含版本号 x.y(.z) 且提到 requests | **requests** 的最新版本是 **2.34.2**。 来源: https://pypi.org/project | ✔ 正确 |
| Q2 | Q | Python 官网是什么 | 回答含 python.org | **Python** 的官方网站是: https://www.python.org/ 标题: Welcome toPyt | ✔ 正确 |
| Q3 | Q | Docker 是什么 | 回答提到容器概念 | 根据多引擎检索结果, 关于 **Docker**: 1. Run AI agents and containers sa | ✔ 正确 |
| Q4 | Q | books.toscrape.com 这个网站是干嘛的 | 回答说明这是爬虫练习沙箱站 | **books.toscrape.com** 的官方网站是: https://books.toscrape.com/ 标 | ✔ 正确 |
| Q5 | Q | xxxxxxxxx (无意义词, 应优雅处理) | 优雅返回无结果, 不崩溃 | 检索关键词 **xxxxxxxxx** 看起来像是无效输入(疑似乱码), 搜索没有意义, 我拒绝瞎编。 请换个正常的关键 | ✔ 正确 |
| Q6 | Q | requests 库的官网是什么 | 回答给出 requests 官方站点 | **requests 库** 的官方网站是: https://requests.pythonlang.cn/ 标题: R | ✔ 正确 |

## 结论

全部题目通过 ✅