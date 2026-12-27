# -*- coding: utf-8 -*-
"""
mini-agent 配置
优先级: 环境变量 > config.json > 默认值
LLM 兼容 OpenAI /chat/completions 协议, 可接 DeepSeek 官方 / agent2api 反代等任意中转
"""
import json
import os
import sys
from pathlib import Path

# exe 打包后 config.json 存放在 exe 旁边; 源码运行时存放在项目根目录
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).parent
else:
    APP_DIR = Path(__file__).parent

# 默认配置
DEFAULTS = {
    # LLM 相关(聊天/Agent 模式需要)
    "llm_enabled": True,          # 无 API Key 时自动降级为 False
    "llm_base_url": "https://api.deepseek.com/v1",  # agent2api 反代只需改这里
    "llm_api_key": "",            # 环境变量 LLM_API_KEY 或 config.json 填写
    "llm_model": "deepseek-chat",
    "max_tool_rounds": 5,         # 单次提问最多允许 Agent 连续调用工具的轮数
    "max_history": 20,            # 保留的最大对话轮数(防爆上下文)

    # 搜索/抓取相关
    "search_backends": ["tavily", "baidu", "bing_html", "so360"],  # 融合的后端列表 (ddgs/ddg_html 国内不可达, 保留在 _BACKENDS 供有外网的环境启用)
    "tavily_api_key": "",         # Tavily 搜索 API Key(也可用环境变量 TAVILY_API_KEY), 为空时自动跳过该后端
    "tavily_search_depth": "basic",  # Tavily 检索深度: basic(快) / advanced(深, 更慢)
    "search_top_k": 6,            # 每个后端取前 k 条
    "fetch_max_chars": 26000,     # web_fetch 返回的最大字符数(长文博客需要靠后段落)
    "fetch_timeout": 15,          # HTTP 超时(秒)
    "crawl_max_pages": 8,         # 站点爬虫最多抓取页数
    "crawl_max_depth": 2,         # 站点爬虫最大深度
    "user_agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0 Safari/537.36"),
}

_config = dict(DEFAULTS)

# 1) 读取 APP_DIR 下的 config.json (可选, 不提交到 git)
_cfg_file = APP_DIR / "config.json"
if _cfg_file.exists():
    try:
        _config.update(json.loads(_cfg_file.read_text(encoding="utf-8")))
    except Exception as e:  # 配置文件损坏不影响主流程
        print(f"[config] config.json 解析失败, 使用默认配置: {e}")

# 2) 环境变量覆盖
_env_map = {
    "LLM_BASE_URL": "llm_base_url",
    "LLM_API_KEY": "llm_api_key",
    "LLM_MODEL": "llm_model",
    "TAVILY_API_KEY": "tavily_api_key",
}
for env_key, cfg_key in _env_map.items():
    val = os.environ.get(env_key)
    if val:
        _config[cfg_key] = val

# 3) 没有 API Key 则自动关闭 LLM 模式, 仅保留直连工具命令
if not _config["llm_api_key"]:
    _config["llm_enabled"] = False


def get(key: str):
    return _config[key]


def as_dict() -> dict:
    return dict(_config)


def update_config(values: dict, persist: bool = False) -> None:
    """运行时更新配置; persist=True 时写入 config.json (GUI 设置面板使用)"""
    _config.update(values)
    if not _config["llm_api_key"]:
        _config["llm_enabled"] = False
    elif values.get("llm_api_key"):
        _config["llm_enabled"] = True
    if persist:
        # 只持久化用户可改的字段
        savable = {k: _config[k] for k in
                   ("llm_base_url", "llm_api_key", "llm_model")}
        _cfg_file.write_text(
            json.dumps(savable, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
