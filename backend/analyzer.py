"""分析コア。

- 媒介中心性: ノードが多いときは k サンプリング近似
- コミュニティ検出: Louvain（networkx 組み込み, seed 固定で再現可能）
- レイアウト: サーバー側 spring_layout（クライアントで O(n^2) 物理をやらない）
- 構造的ギャップ:
    本命 = 「埋め込み空間で近い × グラフ上で遠い × 別コミュニティ」のノートペア
    フォールバック（Ollama 不在時）= コミュニティ間エッジ密度が薄いペア
- 研究質問生成: 上位ギャップペアを Ollama に渡して橋渡しの問いを作る
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re

import networkx as nx
import numpy as np

import config
from vault_loader import Note, load_vault

_COMMUNITY_LABEL_TOP = 2


class AnalysisState:
    """1 Vault 分の分析状態（ローカル単一ユーザー前提のシングルトン）。"""

    def __init__(self) -> None:
        self.vault_path: str = ""
        self.notes: dict[str, Note] = {}
        self.graph: nx.Graph = nx.Graph()
        self.betweenness: dict[str, float] = {}
        self.community_of: dict[str, int] = {}
        self.communities: list[dict] = []
        self.layout: dict[str, tuple[float, float]] = {}
        self.embeddings: dict[str, np.ndarray] = {}   # name -> vec（実在ノートのみ）
        self.gaps: list[dict] = []

    @property
    def loaded(self) -> bool:
        return self.graph.number_of_nodes() > 0


state = AnalysisState()


# ---------------------------------------------------------------- 構造分析

def build(vault_path: str) -> dict:
    notes, edges = load_vault(vault_path, config.EXCERPT_CHARS)

    G = nx.Graph()
    for n in notes.values():
        G.add_node(n.name, exists=n.exists)
    for e in edges:
        G.add_edge(e["source"], e["target"], weight=e["weight"])

    # 媒介中心性（大規模 Vault は近似）
    n_nodes = G.number_of_nodes()
    if n_nodes == 0:
        raise ValueError("Vault に .md ノートが見つかりませんでした")
    if n_nodes > config.BETWEENNESS_SAMPLE_OVER:
        bc = nx.betweenness_centrality(
            G, k=config.BETWEENNESS_SAMPLE_OVER, seed=42, weight=None)
    else:
        bc = nx.betweenness_centrality(G, weight=None)

    # Louvain コミュニティ（孤立ノードは自分だけのコミュニティになる）
    comms = nx.community.louvain_communities(G, weight="weight", seed=42)
    comms = sorted(comms, key=len, reverse=True)
    community_of: dict[str, int] = {}
    communities: list[dict] = []
    for ci, members in enumerate(comms):
        for m in members:
            community_of[m] = ci
        top = sorted(members, key=lambda x: bc.get(x, 0.0), reverse=True)
        label = " / ".join(top[:_COMMUNITY_LABEL_TOP])
        communities.append({
            "id": ci, "size": len(members), "label": label,
            "members_top": top[:8],
        })

    # レイアウト（重み考慮・シード固定）
    k = 1.6 / math.sqrt(n_nodes) if n_nodes > 1 else 0.5
    pos = nx.spring_layout(G, k=k, weight="weight", seed=42,
                           iterations=60 if n_nodes < 2000 else 30)

    state.vault_path = vault_path
    state.notes = notes
    state.graph = G
    state.betweenness = bc
    state.community_of = community_of
    state.communities = communities
    state.layout = {n: (float(x), float(y)) for n, (x, y) in pos.items()}
    state.embeddings = {}
    state.gaps = []

    return summary()


def summary() -> dict:
    G = state.graph
    ghosts = sum(1 for n, d in G.nodes(data=True) if not d.get("exists", True))
    isolated = sum(1 for n in G.nodes if G.degree(n) == 0)
    return {
        "vault_path": state.vault_path,
        "notes": G.number_of_nodes() - ghosts,
        "ghosts": ghosts,
        "links": G.number_of_edges(),
        "communities": len(state.communities),
        "isolated": isolated,
    }


def graph_payload() -> dict:
    """フロントエンド描画用データ。座標・色分け・サイズはここで確定させる。"""
    G = state.graph
    bc = state.betweenness
    max_bc = max(bc.values()) if bc else 1.0
    nodes = []
    for name, d in G.nodes(data=True):
        x, y = state.layout.get(name, (0.0, 0.0))
        nodes.append({
            "name": name,
            "x": x, "y": y,
            "community": state.community_of.get(name, -1),
            "betweenness": round(bc.get(name, 0.0), 6),
            "bc_norm": round(bc.get(name, 0.0) / max_bc, 4) if max_bc > 0 else 0.0,
            "degree": G.degree(name),
            "exists": bool(d.get("exists", True)),
        })
    edges = [
        {"source": u, "target": v, "weight": d.get("weight", 1)}
        for u, v, d in G.edges(data=True)
    ]
    return {"nodes": nodes, "edges": edges, "communities": state.communities}


def keystones(top: int = 20) -> list[dict]:
    """媒介中心性ランキング（要石）。"""
    bc = state.betweenness
    ranked = sorted(bc.items(), key=lambda kv: kv[1], reverse=True)[:top]
    max_bc = ranked[0][1] if ranked and ranked[0][1] > 0 else 1.0
    return [
        {
            "name": name,
            "betweenness": round(v, 6),
            "bar": round(v / max_bc, 4),
            "degree": state.graph.degree(name),
            "community": state.community_of.get(name, -1),
        }
        for name, v in ranked
    ]


# ---------------------------------------------------------------- 埋め込み

_CACHE_FILE = os.path.join(os.path.dirname(__file__), ".embed_cache.json")


def _load_cache() -> dict[str, list[float]]:
    try:
        with open(_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(cache: dict[str, list[float]]) -> None:
    try:
        with open(_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except OSError:
        pass


def _note_key(note: Note) -> str:
    h = hashlib.md5(f"{note.name}::{note.excerpt}".encode("utf-8")).hexdigest()
    return f"{config.OLLAMA_EMBED_MODEL}:{h}"


async def _embed_all() -> None:
    """実在ノート全件の埋め込みを用意する（ディスクキャッシュ付き）。"""
    import ollama
    client = ollama.AsyncClient(host=config.OLLAMA_BASE_URL)
    cache = _load_cache()

    targets = [n for n in state.notes.values() if n.exists and n.excerpt]
    missing = [n for n in targets if _note_key(n) not in cache]

    for i in range(0, len(missing), config.EMBED_BATCH):
        batch = missing[i:i + config.EMBED_BATCH]
        texts = [f"{n.name}\n{n.excerpt}" for n in batch]
        res = await client.embed(model=config.OLLAMA_EMBED_MODEL, input=texts)
        for n, vec in zip(batch, res["embeddings"]):
            cache[_note_key(n)] = vec

    if missing:
        _save_cache(cache)

    embs: dict[str, np.ndarray] = {}
    for n in targets:
        v = cache.get(_note_key(n))
        if v:
            a = np.asarray(v, dtype=np.float32)
            norm = np.linalg.norm(a)
            if norm > 0:
                embs[n.name] = a / norm
    state.embeddings = embs


# ---------------------------------------------------------------- ギャップ検出

def _structure_gaps(top_k: int) -> list[dict]:
    """フォールバック: コミュニティ間エッジ密度が薄いペア。"""
    G = state.graph
    comms = state.communities
    inter: dict[tuple[int, int], int] = {}
    for u, v in G.edges:
        cu, cv = state.community_of.get(u, -1), state.community_of.get(v, -1)
        if cu != cv and cu >= 0 and cv >= 0:
            key = tuple(sorted((cu, cv)))
            inter[key] = inter.get(key, 0) + 1

    results = []
    big = [c for c in comms if c["size"] >= 3]
    for i in range(len(big)):
        for j in range(i + 1, len(big)):
            a, b = big[i], big[j]
            key = tuple(sorted((a["id"], b["id"])))
            bridges = inter.get(key, 0)
            possible = a["size"] * b["size"]
            density = bridges / possible if possible else 0.0
            results.append({
                "type": "community_pair",
                "a": a["label"], "b": b["label"],
                "community_a": a["id"], "community_b": b["id"],
                "bridges": bridges,
                "density": round(density, 5),
                "score": round(1.0 - min(density * 50, 1.0), 4),
            })
    results.sort(key=lambda r: (r["bridges"], r["density"]))
    return results[:top_k]


def _distance_ge3_mask(names: list[str]) -> np.ndarray:
    """ペア (i,j) が「非隣接 かつ 共通近傍なし」＝グラフ距離 3 以上（または非連結）か。"""
    G = state.graph
    adj = {n: set(G.neighbors(n)) for n in names}
    n = len(names)
    mask = np.zeros((n, n), dtype=bool)
    for i in range(n):
        ai = adj[names[i]]
        ai_plus = ai | {names[i]}
        for j in range(i + 1, n):
            b = names[j]
            if b in ai:
                continue                      # 距離1
            if ai_plus & adj[b]:
                continue                      # 距離2（共通近傍あり）
            mask[i, j] = True
    return mask


async def detect_gaps(top_k: int | None = None) -> dict:
    """構造的ギャップの検出。Ollama 不在時は構造のみ分析に自動フォールバック。"""
    top_k = top_k or config.GAP_TOP_K
    try:
        await _embed_all()
        method = "embedding"
    except Exception as e:
        state.gaps = _structure_gaps(top_k)
        return {"method": "structure", "gaps": state.gaps,
                "note": f"Ollama に接続できないため構造のみで分析しました（{type(e).__name__}）。"
                        "意味的ギャップ検出には Ollama + nomic-embed-text が必要です。"}

    names = [n for n in state.embeddings.keys()]
    if len(names) < 4:
        state.gaps = _structure_gaps(top_k)
        return {"method": "structure", "gaps": state.gaps,
                "note": "埋め込み対象ノートが少なすぎるため構造のみで分析しました。"}

    M = np.stack([state.embeddings[n] for n in names])      # (n, d) 正規化済み
    sim = M @ M.T                                            # cosine
    far = _distance_ge3_mask(names)                          # 距離3以上
    comm = np.asarray([state.community_of.get(n, -1) for n in names])
    diff_comm = comm[:, None] != comm[None, :]

    cand = np.triu(far & diff_comm, k=1)
    scores = np.where(cand, sim, -1.0)

    flat = np.argsort(scores, axis=None)[::-1][:top_k * 4]
    gaps: list[dict] = []
    occur: dict[str, int] = {}
    G = state.graph
    for idx in flat:
        i, j = divmod(int(idx), len(names))
        s = float(scores[i, j])
        if s < config.GAP_MIN_SIM:
            break
        a, b = names[i], names[j]
        # 同じノートが一覧を占有しないよう、1ノート最大2件まで
        if occur.get(a, 0) >= 2 or occur.get(b, 0) >= 2:
            continue
        connected = nx.has_path(G, a, b)
        gaps.append({
            "type": "note_pair",
            "a": a, "b": b,
            "community_a": state.community_of.get(a, -1),
            "community_b": state.community_of.get(b, -1),
            "similarity": round(s, 4),
            "graph_distance": (nx.shortest_path_length(G, a, b)
                               if connected else None),
            "score": round(s, 4),
        })
        occur[a] = occur.get(a, 0) + 1
        occur[b] = occur.get(b, 0) + 1
        if len(gaps) >= top_k:
            break

    state.gaps = gaps
    return {"method": "embedding", "gaps": gaps, "note": ""}


# ---------------------------------------------------------------- 研究質問の生成

_QUESTION_PROMPT = """あなたは知識ネットワークの分析者です。以下の2つのノートは、意味的には近いのに、ノート上ではまだ接続されていません（構造的ギャップ）。

ノートA「{a}」:
{a_excerpt}

ノートB「{b}」:
{b_excerpt}

この2つを橋渡しする「研究質問」を日本語で1つだけ生成してください。
条件:
- 疑問文1文のみ。前置き・解説・番号は書かない
- 具体的で、調べる・書くという次の行動につながる問いにする"""


async def generate_question(a: str, b: str) -> str:
    import ollama
    note_a = state.notes.get(a)
    note_b = state.notes.get(b)
    prompt = _QUESTION_PROMPT.format(
        a=a, a_excerpt=(note_a.excerpt[:400] if note_a else ""),
        b=b, b_excerpt=(note_b.excerpt[:400] if note_b else ""),
    )
    client = ollama.AsyncClient(host=config.OLLAMA_BASE_URL)
    res = await client.chat(
        model=config.OLLAMA_CHAT_MODEL,
        messages=[{"role": "user", "content": prompt}],
        options={"num_ctx": config.OLLAMA_NUM_CTX,
                 "num_predict": config.OLLAMA_NUM_PREDICT,
                 "temperature": 0.7},
    )
    return config.strip_think(res["message"]["content"]).strip()


async def generate_questions(pairs: list[tuple[str, str]]) -> list[dict]:
    results = []
    for a, b in pairs:  # 16GB RAM 前提で直列実行（並列はモデルメモリを圧迫）
        try:
            q = await generate_question(a, b)
            results.append({"a": a, "b": b, "question": q, "error": None})
        except Exception as e:
            results.append({"a": a, "b": b, "question": None,
                            "error": f"{type(e).__name__}: {e}"})
    return results


# ---------------------------------------------------------------- つなぐノートの生成

_BRIDGE_PROMPT = """あなたは知識ネットワークの編集者です。以下の2つのノートは、意味的には近いのに、まだリンクされていません。2つを橋渡しする新しいノート（つなぐノート）の題名と本文を書いてください。

ノートA「{a}」:
{a_excerpt}

ノートB「{b}」:
{b_excerpt}

出力形式（厳守）:
- 1行目: 題名。30字以内の「問い」または「主張」。「AとBについて」のような単なる並記や、# などの記号は禁止
- 2行目: 空行
- 3行目以降: 本文3〜6文。ノートAには [[{a}]]、ノートBには [[{b}]] という表記で必ず言及し、両者の緊張関係と、次に調べる・書くべきことを述べる
前置きや解説は書かない。"""

_FNAME_BAD_RE = re.compile(r'[\\/:*?"<>|\[\]#^]')


def _safe_filename(title: str, limit: int = 60) -> str:
    """題名を Windows/Obsidian で安全なファイル名に変換。"""
    name = _FNAME_BAD_RE.sub("", title).strip().strip(".")
    name = re.sub(r"\s+", " ", name)
    return (name[:limit].strip() or "つなぐノート")


def _bridge_fallback(a: str, b: str) -> tuple[str, str]:
    title = f"{a} と {b} をつなぐ問い"
    body = (f"[[{a}]] と [[{b}]] は意味的に近いのに、まだリンクされていない。\n\n"
            "## 問い\n（ここに2つを橋渡しする問いを書く）\n\n## メモ\n- \n")
    return title, body


async def generate_bridge(a: str, b: str) -> tuple[str, str, bool]:
    """つなぐノートの (題名, 本文, LLM使用フラグ) を返す。Ollama 不在時はテンプレート。"""
    try:
        import ollama
        note_a = state.notes.get(a)
        note_b = state.notes.get(b)
        prompt = _BRIDGE_PROMPT.format(
            a=a, a_excerpt=(note_a.excerpt[:400] if note_a else ""),
            b=b, b_excerpt=(note_b.excerpt[:400] if note_b else ""),
        )
        client = ollama.AsyncClient(host=config.OLLAMA_BASE_URL)
        res = await client.chat(
            model=config.OLLAMA_CHAT_MODEL,
            messages=[{"role": "user", "content": prompt}],
            options={"num_ctx": config.OLLAMA_NUM_CTX,
                     "num_predict": max(config.OLLAMA_NUM_PREDICT, 400),
                     "temperature": 0.7},
        )
        text = config.strip_think(res["message"]["content"]).strip()
        title, body = _parse_bridge_output(text)
        if f"[[{a}]]" not in body:
            body += f"\n\n- [[{a}]]"
        if f"[[{b}]]" not in body:
            body += f"\n- [[{b}]]"
        return title, body, True
    except Exception:
        title, body = _bridge_fallback(a, b)
        return title, body, False


def _parse_bridge_output(text: str) -> tuple[str, str]:
    """LLM 出力の最初の非空行を題名、残りを本文として取り出す。"""
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        s = line.strip()
        if s:
            title = s.lstrip("#").strip().strip('「」"\'')
            body = "\n".join(lines[idx + 1:]).strip()
            if not title:
                break
            return title, body
    raise ValueError("LLM 出力から題名を取り出せませんでした")


def save_bridge_note(title: str, body: str, a: str, b: str) -> str:
    """Vault 直下に .md として保存し、ファイル名を返す（既存名は連番で回避）。"""
    if not state.vault_path:
        raise ValueError("Vault が読み込まれていません")
    from datetime import date
    fname = _safe_filename(title)
    path = os.path.join(state.vault_path, f"{fname}.md")
    n = 2
    while os.path.exists(path):
        path = os.path.join(state.vault_path, f"{fname} {n}.md")
        n += 1
    content = (f"---\ncreated: {date.today().isoformat()}\ntype: bridge\n---\n\n"
               f"{body}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return os.path.basename(path)
