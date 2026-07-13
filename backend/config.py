"""盲点マップ (Vault Gap Map) 設定。

Obsidian Vault をグラフ化し、媒介中心性・コミュニティ検出・構造的ギャップを
分析するローカルツール。LLM(Ollama) は「ギャップの意味的採点」と
「研究質問の生成」にのみ使い、構造分析自体は Ollama なしで完結する。
"""
import os
import re

from dotenv import load_dotenv

load_dotenv()

# ---- Ollama（任意。無くても構造分析は動く）----
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip()
OLLAMA_CHAT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5:7b").split(",")[0].strip()
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text").strip()
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "4096"))
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "300"))

# ---- Vault ----
VAULT_PATH = os.getenv("VAULT_PATH", "").strip()  # 未指定なら UI から入力

# ---- 分析パラメータ ----
EXCERPT_CHARS = int(os.getenv("EXCERPT_CHARS", "600"))    # 埋め込みに使う本文冒頭
EMBED_BATCH = int(os.getenv("EMBED_BATCH", "16"))          # 16GB RAM 向け
BETWEENNESS_SAMPLE_OVER = int(os.getenv("BETWEENNESS_SAMPLE_OVER", "800"))
GAP_TOP_K = int(os.getenv("GAP_TOP_K", "30"))
GAP_MIN_SIM = float(os.getenv("GAP_MIN_SIM", "0.55"))      # 意味的類似の下限

_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL)


def strip_think(text: str) -> str:
    if not isinstance(text, str):
        return text
    return _THINK_RE.sub("", text).strip()
