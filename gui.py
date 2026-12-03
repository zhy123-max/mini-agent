# -*- coding: utf-8 -*-
"""mini-agent 图形界面版 (tkinter, 双击即可用)

功能:
  - 聊天模式: 与 Agent 对话, 实时显示工具调用过程
  - 搜索 / 抓取网页 / 爬取站点: 免 Token 直连
  - 设置面板: 配置 LLM 地址 / API Key / 模型, 保存到软件同目录 config.json
"""
import json
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk

if getattr(sys, "frozen", False):
    sys.stdout = sys.stderr = type("S", (), {
        "write": lambda self, *a: None, "flush": lambda self: None})()

import config
from agent import llm
from agent.core import Agent
from agent.tools import crawler, web_fetch, web_search

APP_TITLE = "mini-agent · 爬虫小助手 v1.0"

MODES = ["💬 聊天模式", "🔍 搜索", "🌐 抓取网页", "🕷 爬取站点"]


class MiniAgentGUI:

    def __init__(self, root: tk.Tk):
        self.root = root
        self.agent = Agent()
        self.msgq: queue.Queue = queue.Queue()
        self.busy = False
        self._build_ui()
        self._poll()

    # ------------------------------------------------------------ 界面搭建
    def _build_ui(self):
        self.root.title(APP_TITLE)
        self.root.geometry("860x640")
        self.root.minsize(700, 520)

        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass

        # ---- 设置面板 ----
        cfg = ttk.LabelFrame(self.root, text="LLM 设置 (支持 agent2api 反代, 不填也能用搜索/抓取/爬站)")
        cfg.pack(fill="x", padx=10, pady=(10, 4))

        self.e_base = ttk.Entry(cfg, width=36)
        self.e_key = ttk.Entry(cfg, width=28, show="•")
        self.e_model = ttk.Entry(cfg, width=18)
        self.e_base.insert(0, config.get("llm_base_url"))
        self.e_key.insert(0, config.get("llm_api_key"))
        self.e_model.insert(0, config.get("llm_model"))

        ttk.Label(cfg, text="接口地址").grid(row=0, column=0, padx=(10, 4), pady=4, sticky="e")
        self.e_base.grid(row=0, column=1, padx=2, pady=4, sticky="we")
        ttk.Label(cfg, text="API Key").grid(row=0, column=2, padx=(10, 4), pady=4, sticky="e")
        self.e_key.grid(row=0, column=3, padx=2, pady=4, sticky="we")
        ttk.Label(cfg, text="模型").grid(row=1, column=0, padx=(10, 4), pady=4, sticky="e")
        self.e_model.grid(row=1, column=1, padx=2, pady=4, sticky="we")
        self.btn_save = ttk.Button(cfg, text="保存设置", command=self._save_cfg)
        self.btn_save.grid(row=1, column=3, padx=2, pady=4, sticky="we")
        self.lbl_status = ttk.Label(cfg, foreground="#666")
        self.lbl_status.grid(row=2, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 4))
        cfg.columnconfigure(1, weight=1)
        cfg.columnconfigure(3, weight=1)
        self._refresh_status()

        # ---- 模式选择 + 输入行 (先打包, 固定在窗口底部) ----
        bottom = ttk.Frame(self.root)
        bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 10))

        self.mode = tk.StringVar(value=MODES[0])
        for m in MODES:
            ttk.Radiobutton(bottom, text=m, value=m, variable=self.mode).pack(
                side="left", padx=(0, 10))

        self.ent = ttk.Entry(bottom, font=("Microsoft YaHei UI", 11))
        self.ent.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=4)
        self.ent.bind("<Return>", lambda e: self._submit())
        self.btn_send = ttk.Button(bottom, text="发送", command=self._submit)
        self.btn_send.pack(side="left")

        # ---- 聊天记录区 (占满剩余空间) ----
        frame = ttk.Frame(self.root)
        frame.pack(fill="both", expand=True, padx=10, pady=6)
        sb = ttk.Scrollbar(frame, orient="vertical")
        sb.pack(side="right", fill="y")
        self.txt = tk.Text(frame, wrap="word", state="disabled", yscrollcommand=sb.set,
                           font=("Microsoft YaHei UI", 11), padx=10, pady=8)
        self.txt.pack(side="left", fill="both", expand=True)
        sb.config(command=self.txt.yview)
        for tag, kw in {
            "user": {"foreground": "#1a56db", "font": ("Microsoft YaHei UI", 11, "bold")},
            "tool": {"foreground": "#b45309", "font": ("Microsoft YaHei UI", 10)},
            "dim": {"foreground": "#8a8a8a", "font": ("Microsoft YaHei UI", 9)},
            "err": {"foreground": "#c0392b"},
            "sys": {"foreground": "#0a7d43"},
        }.items():
            self.txt.tag_configure(tag, **kw)

        self.ent.focus_set()

        self._append("sys", "欢迎使用 mini-agent! 直接输入问题开始对话 (聊天模式需先在上方填写 API Key);\n"
                     "切换到 搜索/抓取/爬取 模式可免 Key 直连爬虫。输入 /clear 可清空记录。\n")

    # ------------------------------------------------------------ 工具函数
    def _append(self, tag: str, text: str, end="\n"):
        self.txt.configure(state="normal")
        self.txt.insert("end", text + end, tag)
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _refresh_status(self):
        if config.get("llm_enabled"):
            self.lbl_status.config(
                text=f"● 聊天已启用: {config.get('llm_model')}", foreground="#0a7d43")
        else:
            self.lbl_status.config(text="○ 聊天未启用 (未填 Key)", foreground="#b45309")

    def _save_cfg(self):
        config.update_config({
            "llm_base_url": self.e_base.get().strip(),
            "llm_api_key": self.e_key.get().strip(),
            "llm_model": self.e_model.get().strip() or "deepseek-chat",
        }, persist=True)
        self._refresh_status()
        self._append("sys", "✔ 设置已保存到 config.json\n")

    # ------------------------------------------------------------ 提交与后台线程
    def _submit(self):
        if self.busy:
            return
        text = self.ent.get().strip()
        if not text:
            return
        if text in ("/clear", "/quit"):
            self.agent.reset()
            self.txt.configure(state="normal")
            self.txt.delete("1.0", "end")
            self.txt.configure(state="disabled")
            self.ent.delete(0, "end")
            self._append("sys", "对话记录与记忆已清空\n")
            return

        mode = self.mode.get()
        # 斜杠命令优先于模式选择: /search /fetch /crawl
        if text.startswith("/search "):
            mode, text = MODES[1], text[8:]
        elif text.startswith("/fetch "):
            mode, text = MODES[2], text[7:]
        elif text.startswith("/crawl "):
            mode, text = MODES[3], text[7:]

        self.ent.delete(0, "end")
        self._append("user", f"你 ({mode[2:]}) > {text}")
        self.busy = True
        self.btn_send.state(["disabled"])
        threading.Thread(target=self._worker, args=(mode, text),
                         daemon=True).start()

    def _emit(self, kind, data):
        self.msgq.put(("event", kind, data))

    def _worker(self, mode: str, text: str):
        try:
            if mode == MODES[1]:  # 搜索
                result = web_search.web_search(text)
            elif mode == MODES[2]:  # 抓取网页
                result = web_fetch.fetch_markdown(text)
            elif mode == MODES[3]:  # 爬取站点
                result = crawler.crawl_site(text)
            else:  # 聊天
                result = self.agent.chat(text, on_event=self._emit)
            self.msgq.put(("done", result, None))
        except llm.LLMError as e:
            self.msgq.put(("done", None, f"LLM 出错: {e}"))
        except Exception as e:
            self.msgq.put(("done", None, f"出错: {e}"))

    def _poll(self):
        try:
            while True:
                item = self.msgq.get_nowait()
                if item[0] == "event":
                    _, kind, data = item
                    if kind == "tool_call":
                        name, args = data
                        self._append("tool",
                                     f"⚡ 调用工具 {name} {json.dumps(args, ensure_ascii=False)}")
                    else:
                        name, preview = data
                        self._append("dim", f"   ✔ {name} 完成")
                else:
                    _, result, err = item
                    if err:
                        self._append("err", err)
                    else:
                        self._append("", result if isinstance(result, str)
                                     else str(result))
                    self.busy = False
                    self.btn_send.state(["!disabled"])
        except queue.Empty:
            pass
        self.root.after(120, self._poll)


def main():
    root = tk.Tk()
    app = MiniAgentGUI(root)
    # 演示/自动化模式: python gui.py --demo "/search docker tutorial"
    if "--demo" in sys.argv:
        i = sys.argv.index("--demo")
        if i + 1 < len(sys.argv):
            demo_text = sys.argv[i + 1]
            root.after(1500, lambda: (app.ent.insert(0, demo_text), app._submit()))
    root.mainloop()


if __name__ == "__main__":
    main()
