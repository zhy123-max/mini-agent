# mini-agent 🕷️

一个以**爬虫能力为核心**的命令行/桌面小 Agent，参考 DeepSeek 开源 harness 的极简风格实现：
`用户提问 → LLM 决策 → 调用工具 → 结果回喂 → 循环` 的经典 Agent 循环，外加一套
**不依赖 LLM 也能跑**的直连爬虫命令。

> 课程作业项目 · 欢迎互相学习，觉得有用请顺手点个 Star ⭐

## 📸 界面预览

**桌面版（双击 mini-agent.exe 即可用）**：

![GUI 主界面](docs/screenshot_main.png)

**多后端融合搜索演示**：

![搜索演示](docs/screenshot_search.png)

## ✨ 核心特性

| 模块 | 说明 | 亮点 |
|---|---|---|
| `web_search` | **多搜索后端融合** | 同时调用 Tavily(可选 API)、百度(纯爬虫, 带跨进程节流)、Bing HTML 版(纯爬虫)、360 搜索(纯爬虫) 等后端，并发查询 → 相关性校验(丢弃答非所问的限流结果) → URL 归一化去重 → 轮流交错合并 → 关键词重叠度重排 |
| `web_fetch` | 网页抓取 | 编码自动识别、正文降噪(去 script/nav/footer)、HTML → Markdown 结构化输出，类似 Jina Reader 的极简实现 |
| `web_extract` | 云阅读服务 | 调用 Tavily Extract 在服务端渲染后提取正文，用于绕过 JS 壳页/反爬/地区限制（`web_fetch` 失败时的兜底阅读器） |
| `crawl_site` | 站点爬虫 | BFS 广度优先、同域限制、深度/页数双限制、遵守 robots.txt |
| `crawl_list` | 列表栏目统计 | 自动翻页抓取 `list.htm/list2.htm...` 栏目页，抽取日期+标题并按日期区间统计条数与月份分布 |
| `read_skill` | 渐进式披露 | 主提示词只保留通用工作流；图表读数/列表统计/主页字段/论文信息/视频统计/交叉核实等**操作手册**存于 `agent/skills.py`，由 Agent 按需读取，不把长篇方法论塞进每次请求 |
| `chart_read` | 图表像素分析 | 对折线图做像素级分析：识别彩色曲线、推断等间距数据点、逐点比较高低、拟合 x 轴刻度线，弥补视觉模型读折线容易错位的短板（跑分适配器提供） |
| `view_image` | 多模态看图 | 直接把网页图片喂给视觉模型，支持 `region=[x0,y0,x1,y1]` 裁剪局部放大（跑分适配器提供） |
| Agent 循环 | function calling | 手写 OpenAI 兼容工具调用循环，不依赖 openai SDK，全程可见工具调用 trace |
| CLI 聊天 | 命令行交互 | rich 渲染、多轮对话记忆、直连命令免 Token 可用 |

> 设计原则（参考专业 Agent 的渐进式披露思路）：**系统提示词只写"做什么、按什么顺序做、什么不能做"**；
> 工具描述写清"何时用、返回什么"；具体任务类型的方法论放进 `read_skill` 手册按需加载；
> 模型不擅长的确定性计算（如折线图逐点比较）交给专门工具，而不是靠提示词反复叮嘱。

## 🚀 快速开始

### 方式一：Windows 桌面版（推荐，无需装 Python）

双击 `dist/mini-agent.exe` 即可，无需安装任何环境：

- 顶部设置面板填入 LLM 接口地址 / API Key / 模型 → 点"保存设置"（保存到 exe 同目录 `config.json`）；
- 底部选择模式：💬 聊天模式（Agent 自动决定调哪个工具）/ 🔍 搜索 / 🌐 抓取网页 / 🕷 爬取站点；
- 输入框回车或点"发送"，工具调用过程实时可见；`/clear` 清空记录。

> exe 支持 `--demo` 参数用于自动化演示：`mini-agent.exe --demo "/search docker tutorial"`

### 方式二：命令行版（源码运行）

```bash
pip install -r requirements.txt

# 1) 免 Token 直连命令 (不配置任何 Key 即可使用)
python main.py /search "Python 爬虫教程"
python main.py /fetch https://github.com/openai/openai-python
python main.py /crawl https://books.toscrape.com

# 2) 完整聊天模式 (Agent 自动决定何时搜索/抓取/爬站)
python main.py

# 3) 图形界面版 (源码)
python gui.py
```

> 提示：在 Git Bash 下运行时斜杠参数会被路径转换，请加 `MSYS_NO_PATHCONV=1` 前缀或使用不带斜杠的写法；PowerShell/CMD 无此问题。

### 自行打包 exe

```bash
pip install pyinstaller
pyinstaller --onefile --name mini-agent gui.py
# 产物在 dist/mini-agent.exe
```

## 🔑 Token 配置（支持 agent2api 反代）

本项目使用 **OpenAI 兼容协议**，纯 `requests` 直连，任何中转都可用。
三种配置方式（优先级：环境变量 > `config.json` > 默认值）：

```bash
# 方式一: 环境变量
export LLM_BASE_URL="https://api.deepseek.com/v1"   # 换成你的 agent2api 反代地址
export LLM_API_KEY="sk-xxxx"
export LLM_MODEL="deepseek-chat"

# 方式二: 在项目根目录新建 config.json (已被 .gitignore 排除, 不会泄露)
```

```json
{
  "llm_base_url": "https://api.deepseek.com/v1",
  "llm_api_key": "sk-xxxx",
  "llm_model": "deepseek-chat"
}
```

> 没有配置 Key 时程序会自动降级：聊天模式关闭，但 `/search` `/fetch` `/crawl` 直连命令照常可用。

### 可选：Tavily 搜索 API（提升搜索质量）

多后端融合里内置了 Tavily 官方搜索 API 作为可选后端（未配置时自动跳过，其余后端照常工作）：

```bash
export TAVILY_API_KEY="tvly-xxxx"     # 方式一: 环境变量
```
或在 `config.json` 里加 `"tavily_api_key": "tvly-xxxx"`（已在 .gitignore 中，不会提交）。

## 🏗️ 项目结构

```
mini-agent/
├── main.py                  # CLI 聊天入口 (聊天模式 + 直连命令)
├── gui.py                   # ★ 桌面图形界面 (tkinter, 可打包成 exe)
├── config.py                # 配置中心 (环境变量 / config.json / 默认值)
├── agent/
│   ├── core.py              # ★ Agent 核心循环 (harness)
│   ├── llm.py               # OpenAI 兼容客户端 (纯 requests, 可接 agent2api)
│   ├── skills.py            # 任务操作手册 (渐进式披露, read_skill 按需加载)
│   └── tools/
│       ├── registry.py      # 工具注册中心 (JSON Schema + 分发)
│       ├── web_search.py    # ★ 多后端搜索融合
│       ├── web_fetch.py     # 网页抓取 → Markdown
│       ├── web_extract.py   # 云阅读服务 (Tavily Extract 兜底阅读)
│       ├── listing.py       # 列表栏目翻页统计 (crawl_list)
│       ├── chart.py         # 折线图像素级分析 (chart_read)
│       ├── netopt.py        # 网络优化 (IPv4 优先解析)
│       └── crawler.py       # BFS 站点爬虫 (robots.txt)
├── docs/                    # 界面截图
├── requirements.txt
└── README.md
```

## 🔄 Agent 工作流程

```
用户提问
   │
   ▼
┌──────────┐   需要联网?    ┌─────────────┐
│   LLM    │──是──────────▶│  工具执行    │
│ (决策)   │◀──结果回喂────│ web_search  │  最多循环 5 轮
└──────────┘               │ web_fetch   │
   │ 否                    │ crawl_site  │
   ▼                       └─────────────┘
最终回答 (含来源链接)
```

聊天模式下可以清楚看到每一步工具调用过程（类似 deepseek harness 的 trace 输出）：

```
你 > 帮我查一下 requests 库最新版本号
⚡ 调用工具 web_search {"query": "requests python 最新版本"}
✔ web_search 完成 搜索 [requests python 最新版本] 共 6 条...
⚡ 调用工具 web_fetch {"url": "https://pypi.org/project/requests/"}
✔ web_fetch 完成 标题: requests · PyPI...
```

## 🧪 自动评测 (harness 式检查)

内置 `eval.py` 评测器：**23 道题、5 大类**，每题配自动判分器，一条命令回归测试：

```bash
python eval.py          # 全部评测, 报告写入 docs/eval_report.md
python eval.py --cat Q  # 只跑问答类
```

| 类别 | 题数 | 检查内容 |
|---|---|---|
| S 搜索相关性 | 5 | 官方文档/目标站点是否命中 |
| D 融合去重 | 3 | 多后端标记、URL 无重复 |
| F 网页抓取 | 6 | 正文提取、编码、错误处理 |
| C 站点爬虫 | 3 | 页数上限、robots.txt、错误处理 |
| Q 检索式问答 | 6 | 版本查询/官网查询/概念问答/无效输入 |

当前成绩：**23/23 = 100%** (目标 ≥90%)。评测驱动的改进记录：

| 轮次 | 准确率 | 错题 → 修复 |
|---|---|---|
| R1 | 87% (20/23) | robots.txt 4xx 误判禁止爬取 → 自抓 robots 并容错 |
| R2 | 96% (22/23) | 无效关键词不再瞎编 → 加乱码检测 |
| R3 | 96% (22/23) | 搜索等待 30s → 15s 截止时间快速返回 |
| R4 | **100% (23/23)** | 文档类查询自动改写(query rewriting)命中官方文档 |

## 🔀 多后端搜索融合策略

1. **并发查询**：各后端线程池并发，单个后端失败不影响整体（容错降级），10s 截止、4s 提前返回；
2. **相关性校验**：统计每个后端 top 结果与查询的字符重叠覆盖率（英文按词、中文按二元组）；
   搜索引擎被限流时常常只按查询第一个词返回词典/百科条目（如问纪录片却返回"European 是什么意思"），
   这类覆盖率只有 0.1 左右的结果会被判为"答非所问"并丢弃，只保留匹配度达标的后端；
3. **URL 归一化去重**：小写域名 + 剥离 `utm_*`/`spm`/`from` 等跟踪参数；
4. **轮流交错合并**（round-robin）：保证每个引擎的结果公平混排，不被单一引擎霸屏；
5. **重排打分**：`关键词重叠度 × 2 + 多引擎命中数 × 1.5`，被多个引擎同时命中的结果更靠前；
6. **反爬节流**：百度对短时间高频请求会跳验证码页，`_baidu_gate_allow` 用系统临时目录里的
   时间戳文件跨进程限制最小请求间隔，触发验证码后进入冷却期自动跳过百度（其它后端照常）。

## ⚠️ 免责声明

本项目仅用于课程学习。使用爬虫功能时请遵守目标网站的 `robots.txt` 与服务条款，
控制请求频率，勿用于任何违法或商业用途。

## 📄 License

MIT
