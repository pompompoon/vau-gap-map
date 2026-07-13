"""Obsidian Vault ローダー。

.md を走査して [[wikilink]] と [text](note.md) 形式の Markdown リンクを
解決し、ノート=ノード / リンク=エッジ のグラフ素材を作る。
Obsidian 特有の挙動に合わせた仕様:

- [[Target|alias]] / [[Target#heading]] は Target 部分だけを使う
- ![[image.png]] 等の添付埋め込みは無視（拡張子付きターゲットを除外）
- Markdown リンクは相対パス→Vault ルート相対→ファイル名の順で解決し、
  %20 等の URL エンコードをデコードする（Obsidian の挙動に準拠）
- ![alt](image.png) の画像埋め込み・http(s) 等の外部リンクは無視
- コードフェンス ``` 内・インラインコード内のリンクは数えない
- リンク解決は大文字小文字を無視（Obsidian の挙動に準拠）
- 存在しないノートへのリンクは「ゴースト（未作成ノート）」として残す
  — 未作成ノートは書く予定だった証拠であり、盲点分析の素材になる
"""
from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from urllib.parse import unquote

_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\|#]+)(?:#[^\[\]\|]*)?(?:\|[^\[\]]*)?\]\]")
# [text](target) / ![alt](target) / [text](<target with spaces>) / [text](target "title")
_MDLINK_RE = re.compile(
    r"(!?)\[([^\]]*)\]\(\s*(<[^<>]+>|[^()\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_MD_NOISE_RE = re.compile(r"[#>*_`\[\]!]|\(https?://[^)]*\)")
_ATTACHMENT_EXT = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf",
    ".mp3", ".mp4", ".mov", ".wav", ".zip", ".xlsx", ".docx", ".pptx",
    ".canvas", ".excalidraw",
)

_SKIP_DIRS = {".obsidian", ".trash", ".git", "node_modules"}


@dataclass
class Note:
    name: str            # 表示名（ファイル名 stem）
    path: str            # Vault 相対パス（ゴーストは ""）
    exists: bool = True
    chars: int = 0
    excerpt: str = ""
    out_links: list[str] = field(default_factory=list)


def _clean_body(text: str) -> str:
    """フロントマター・コード領域を除いた本文。リンク抽出用。"""
    text = _FRONTMATTER_RE.sub("", text)
    text = _FENCE_RE.sub("", text)
    text = _INLINE_CODE_RE.sub("", text)
    return text


def _make_excerpt(text: str, limit: int) -> str:
    """埋め込み・LLM プロンプト用の素朴なプレーンテキスト抜粋。"""
    body = _clean_body(text)
    body = _WIKILINK_RE.sub(lambda m: m.group(2), body)  # [[A|B]] -> A
    body = _MDLINK_RE.sub(lambda m: m.group(2), body)    # [text](x) -> text
    body = _MD_NOISE_RE.sub(" ", body)
    body = re.sub(r"\s+", " ", body).strip()
    return body[:limit]


def _md_link_target(raw: str) -> str | None:
    """Markdown リンクのターゲットをノート参照文字列に正規化。

    ノートを指し得ない場合（外部 URL・アンカーのみ・添付ファイル）は None。
    返り値は拡張子 .md を落とした相対パス風文字列（例: "sub/Note"）。
    """
    target = raw.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    if not target or target.startswith("#"):
        return None                      # アンカーのみ（同一ノート内リンク）
    if _URL_SCHEME_RE.match(target):
        return None                      # http(s):, mailto:, obsidian: 等
    target = unquote(target)             # %20 → 空白 など
    target = target.split("#", 1)[0].strip().replace("\\", "/")
    if not target:
        return None
    low = target.lower()
    if low.endswith(_ATTACHMENT_EXT):
        return None                      # 添付ファイル
    if low.endswith(".md"):
        target = target[:-3]
    return target or None


def load_vault(root: str, excerpt_chars: int = 600) -> tuple[dict[str, Note], list[dict]]:
    """Vault を読み、(notes, edges) を返す。

    notes: name -> Note（ゴースト含む）
    edges: [{source, target, weight}]（無向マージ済み）
    """
    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Vault ディレクトリが見つかりません: {root}")

    notes: dict[str, Note] = {}
    lower_index: dict[str, str] = {}  # 小文字 stem -> 正式名
    path_index: dict[str, str] = {}   # 小文字 相対パス（拡張子なし）-> 正式名

    # ---- パス走査（1st pass: ノード確定）----
    md_files: list[tuple[str, str]] = []  # (abs_path, rel_path)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if not fn.lower().endswith(".md"):
                continue
            ap = os.path.join(dirpath, fn)
            rel = os.path.relpath(ap, root).replace("\\", "/")
            md_files.append((ap, rel))

    for ap, rel in md_files:
        stem = os.path.splitext(os.path.basename(rel))[0]
        name = stem
        if stem.lower() in lower_index and lower_index[stem.lower()] != stem:
            # stem 衝突（別フォルダに同名ノート）→ 相対パスで区別
            name = os.path.splitext(rel)[0]
        notes[name] = Note(name=name, path=rel)
        lower_index.setdefault(stem.lower(), name)
        path_index[os.path.splitext(rel)[0].lower()] = name

    # ---- 2nd pass: 本文読み込み + リンク抽出 ----
    pair_weight: dict[tuple[str, str], int] = {}
    for ap, rel in md_files:
        stem = os.path.splitext(os.path.basename(rel))[0]
        name = lower_index.get(stem.lower(), stem)
        try:
            with open(ap, encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            continue
        note = notes[name]
        note.chars = len(raw)
        note.excerpt = _make_excerpt(raw, excerpt_chars)

        def _add_link(resolved: str) -> None:
            if resolved == name:
                return  # 自己ループは除外
            note.out_links.append(resolved)
            key = tuple(sorted((name, resolved)))
            pair_weight[key] = pair_weight.get(key, 0) + 1

        def _ghost(display: str, low_key: str) -> str:
            """未作成ノート（ゴースト）ノードを登録して名前を返す。"""
            if display not in notes:
                notes[display] = Note(name=display, path="", exists=False)
            lower_index.setdefault(low_key, display)
            return display

        body = _clean_body(raw)
        cur_dir = posixpath.dirname(rel)

        # --- [[wikilink]] ---
        for m in _WIKILINK_RE.finditer(body):
            target = m.group(2).strip()
            if not target or target.lower().endswith(_ATTACHMENT_EXT):
                continue
            resolved = lower_index.get(target.lower())
            if resolved is None:
                resolved = _ghost(target, target.lower())
            _add_link(resolved)

        # --- [text](note.md) Markdown リンク ---
        for m in _MDLINK_RE.finditer(body):
            if m.group(1):
                continue  # ![...](...) 画像等の埋め込み
            target = _md_link_target(m.group(3))
            if target is None:
                continue
            # 解決: ノートからの相対パス → Vault ルート相対 → ファイル名のみ
            resolved = None
            for cand in (posixpath.normpath(posixpath.join(cur_dir, target)),
                         posixpath.normpath(target)):
                resolved = path_index.get(cand.lower())
                if resolved is not None:
                    break
            if resolved is None:
                base = posixpath.basename(target)
                resolved = lower_index.get(base.lower())
                if resolved is None:
                    resolved = _ghost(base, base.lower())  # ゴースト
            _add_link(resolved)

    edges = [
        {"source": a, "target": b, "weight": w}
        for (a, b), w in sorted(pair_weight.items(), key=lambda kv: -kv[1])
    ]
    return notes, edges
