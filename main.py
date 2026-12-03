# -*- coding: utf-8 -*-
"""mini-agent —— 命令行聊天入口

用法:
  python main.py                  # 进入聊天模式 (需配置 LLM_API_KEY)
  python main.py /search 关键词    # 免 Token 直连搜索
  python main.py /fetch <url>     # 免 Token 直连抓取网页
  python main.py /crawl <url>     # 免 Token 直连爬取站点

聊天模式内置命令:
  /search <关键词>   直连搜索(不走 LLM)
  /fetch <url>      直连抓取网页
  /crawl <url>      直连爬取站点
  /backends         查看当前启用的搜索后端
  /clear            清空对话记忆
  /help             帮助
  /quit             退出
"""
import json
import sys

# Windows 控制台强制 UTF-8, 避免中文乱码
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule

import config
from agent import llm
from agent.core import Agent
from agent.tools import crawler, web_fetch, web_search

console = Console()

BANNER = r"""
 __  __ _       _         _____                _
|  \/  (_) __ _| |__ _  _|_   _| _ __ _ _ __| |_
| |\/| | |/ _` | '_ \ \/ /  | || '_/ _` | '_ \  _|
|_|  |_|_|\__, |_.__/\_(_)  |_||_| \__,_| .__/\__|
          |___/                         |_|   v1.0
"""

HELP = """[bold cyan]可用命令[/bold cyan]
  /search <关键词>   多引擎融合搜索 (免 Token)
  /fetch <url>       抓取网页转 Markdown (免 Token)
  /crawl <url>       BFS 爬取站点摘要 (免 Token)
  /backends          查看启用的搜索后端
  /clear             清空对话记忆
  /help              显示本帮助
  /quit              退出
其他任意文本将作为提问交给 Agent (聊天模式需配置 LLM_API_KEY)"""


def print_event(kind: str, data):
    """渲染 Agent 的工具调用过程(类似 deepseek harness 的 trace 输出)"""
    if kind == "tool_call":
        name, args = data
        console.print(
            f"[bold yellow]⚡ 调用工具[/bold yellow] [magenta]{name}[/magenta] "
            f"[dim]{json.dumps(args, ensure_ascii=False)}[/dim]"
        )
    elif kind == "tool_result":
        name, preview = data
        preview = preview.replace("\n", " ")[:200]
        console.print(f"[green]✔ {name} 完成[/green] [dim]{preview}...[/dim]")


def run_direct(cmd: str, arg: str):
    """免 Token 直连命令 (兼容带/不带斜杠前缀, 规避 Git Bash 路径转换)"""
    cmd = "/" + cmd.lstrip("/")
    if cmd == "/search":
        if not arg:
            console.print("[red]用法: /search <关键词>[/red]")
            return
        console.print(Panel(web_search.web_search(arg), title="多后端融合搜索",
                            border_style="cyan"))
    elif cmd == "/fetch":
        if not arg:
            console.print("[red]用法: /fetch <url>[/red]")
            return
        console.print(Panel(web_fetch.fetch_markdown(arg), title="网页抓取",
                            border_style="cyan"))
    elif cmd == "/crawl":
        if not arg:
            console.print("[red]用法: /crawl <url>[/red]")
            return
        console.print(Panel(crawler.crawl_site(arg), title="站点爬虫",
                            border_style="cyan"))


def main():
    argv = sys.argv[1:]
    agent = Agent()

    console.print(f"[bold cyan]{BANNER}[/bold cyan]")
    llm_on = config.get("llm_enabled")
    console.print(
        f"搜索后端: [magenta]{', '.join(config.get('search_backends'))}[/magenta] | "
        f"LLM: {'[green]' + config.get('llm_model') + ' @ ' + config.get('llm_base_url') + '[/green]' if llm_on else '[red]未配置 API Key (聊天模式关闭, 直连命令可用)[/red]'}"
    )
    console.print("输入 [bold]/help[/bold] 查看命令, [bold]/quit[/bold] 退出\n")

    # 一次性命令: python main.py /search 关键词
    if argv:
        run_direct(argv[0], " ".join(argv[1:]))
        return

    while True:
        try:
            user_input = console.input("[bold green]你 >[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user_input:
            continue
        if user_input in ("/quit", "/exit", "exit", "quit"):
            break
        if user_input == "/help":
            console.print(HELP)
            continue
        if user_input == "/backends":
            console.print(f"启用后端: {config.get('search_backends')}")
            continue
        if user_input == "/clear":
            agent.reset()
            console.print("[dim]对话记忆已清空[/dim]")
            continue
        if user_input.startswith(("/search", "/fetch", "/crawl")):
            parts = user_input.split(maxsplit=1)
            run_direct(parts[0], parts[1] if len(parts) > 1 else "")
            continue


        console.print(Rule("Agent 思考中", style="dim"))
        try:
            reply = agent.chat(user_input, on_event=print_event)
        except llm.LLMError as e:
            console.print(f"[red]LLM 出错: {e}[/red]")
            continue
        console.print(Rule("回答", style="dim"))
        console.print(Panel(Markdown(reply), border_style="blue"))


if __name__ == "__main__":
    main()
