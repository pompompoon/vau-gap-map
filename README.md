# 盲点マップ — Vault Gap Map

Obsidian Vault をナレッジグラフに変換し、**媒介中心性・コミュニティ検出・構造的ギャップ**を
可視化する InfraNodus 風のローカルツール。

「意味的には近いのに、ノート上ではまだつながっていない」ペアを盲点として検出し、
そのギャップを埋めるための**研究質問**をローカル LLM で自動生成する。

動作想定: Windows / 16GB RAM / Ollama（qwen3.5:4b + nomic-embed-text）

<img width="954" height="409" alt="image" src="https://github.com/user-attachments/assets/f96a0b55-376c-4814-9fa6-aa8b46699fff" />
<img width="956" height="415" alt="image" src="https://github.com/user-attachments/assets/94c5c5a4-c209-4058-9cec-5db276fbb16f" />
<img width="956" height="413" alt="image" src="https://github.com/user-attachments/assets/ef21f984-65e3-4abd-b717-4d059eca8599" />





## 何が分かるか

| 分析 | 見えるもの | UI |
|---|---|---|
| 媒介中心性 | 複数テーマを橋渡しする「要石」ノート。抜くとグラフが分断される中心 | 要石タブ（アンバーのバー）+ グラフのノードサイズ・ハロー |
| コミュニティ検出（Louvain） | 自分のノートが実際は何テーマに分かれているか | サイドバーの凡例（クリックで表示切替）+ ノード色 |
| 構造的ギャップ | 「埋め込みでは近い × グラフでは遠い（距離3以上）× 別コミュニティ」のペア＝知識の盲点 | 盲点タブ + グラフ上の赤破線 |
| 研究質問の生成 | ギャップを埋めるための「まだ立てていない問い」 | 盲点カードの「問いを生成」ボタン |
| 未作成ノート（ゴースト） | リンクだけ張って書いていないノート＝書く予定だった証拠 | 破線の中抜きノード |

## ギャップ検出の設計

単に「コミュニティ間エッジが少ないペア」を出すだけでは弱い。本ツールの本命は
**意味と構造の乖離**である:

```
候補ペア (A, B) の条件:
  1. 別コミュニティに属する
  2. グラフ距離 3 以上（非隣接 かつ 共通近傍なし）または非連結
  3. 埋め込み（nomic-embed-text）の cosine 類似度 >= GAP_MIN_SIM (既定 0.55)

スコア = cosine 類似度。上位 GAP_TOP_K 件（1ノート最大2件まで）
```

距離3以上の判定は全ペア最短経路を計算せず「非隣接 かつ 共通近傍なし」の
集合演算で済ませているため、数千ノートでも軽い。

Ollama が起動していない場合は、コミュニティ間ブリッジ本数の少ないペアを出す
**構造のみ分析**に自動フォールバックする（構造分析自体に LLM は不要）。

## Obsidian パース仕様

- `[[Target|alias]]` / `[[Target#heading]]` → Target 部分のみ使用
- `![[image.png]]` 等の添付埋め込みは無視（拡張子付きターゲットを除外）
- コードフェンス ``` 内・インラインコード内のリンクは数えない
- リンク解決は大文字小文字を無視（Obsidian の挙動に準拠）
- フロントマターは本文から除去
- 存在しないノートへのリンクは「未作成ノート」としてグラフに残す
- `.obsidian` `.trash` `.git` などのディレクトリはスキップ
- 同名ノートが別フォルダにある場合は相対パスで区別

## セットアップ

```bash
cd vault-gap-map/backend
pip install -r requirements.txt

# Ollama モデル（意味的ギャップ検出・問い生成に使用。構造分析だけなら不要）
ollama pull qwen2.5:7b
ollama pull nomic-embed-text

copy .env.example .env   # 必要なら VAULT_PATH を設定

uvicorn main:app --host 0.0.0.0 --port 8100 --reload
```

ブラウザで `http://localhost:8100/` を開く。
（ポート 8100 は LightRAG アプリ(8000)と同時起動できるようにするための既定）

## 使い方

1. サイドバーに Vault のパス（例 `C:\Users\you\Documents\vault`）を入れて「読み込んで分析」
   - グラフ構築・中心性・コミュニティ・レイアウトまで一気に実行（LLM 不使用・数秒〜数十秒）
2. **グラフタブ**: コミュニティ色分け + 媒介中心性でノードサイズ。凡例クリックでコミュニティの表示切替
3. **盲点タブ**: 「ギャップを分析」→ 全ノートの埋め込み計算（初回のみ時間がかかる。
   ディスクキャッシュされるので2回目以降は即座）→ 盲点ペアがスコア順に並ぶ
4. 各盲点の「問いを生成」で、その2ノートを橋渡しする研究質問を qwen2.5:7b が生成
5. グラフタブに戻ると、盲点が**赤破線**でクラスター間に描かれている

## アーキテクチャ

```
Obsidian Vault (.md)
  ↓ vault_loader.py     [[wikilink]] パース → ノード/エッジ
  ↓ analyzer.py
      ├─ betweenness_centrality  （>800ノードは k サンプリング近似）
      ├─ louvain_communities     （seed=42 固定・再現可能）
      ├─ spring_layout           （レイアウトはサーバー側で計算）
      ├─ detect_gaps             （埋め込み×構造の乖離スコア / 構造フォールバック）
      └─ generate_questions      （Ollama qwen2.5:7b・直列実行で16GBを守る）
  ↓ main.py (FastAPI)
static/index.html （単一HTML・Canvas 描画はパン/ズーム/ホバーのみ＝物理計算なし）
```

クライアント側で O(n²) の力学シミュレーションを回さないため、
数千ノートの Vault でも描画が破綻しない。

## API

| メソッド | エンドポイント | 説明 |
|---|---|---|
| GET | `/api/health` | Ollama 接続確認・既定 Vault パス |
| POST | `/api/vault/load` | Vault 読み込み + 構造分析 + レイアウト |
| GET | `/api/graph` | 描画用グラフデータ（座標・コミュニティ・中心性込み） |
| GET | `/api/keystones` | 媒介中心性 Top 20 |
| POST | `/api/gaps` | 構造的ギャップ検出（埋め込み / 構造フォールバック） |
| POST | `/api/questions` | ギャップペアへの研究質問生成（最大10ペア） |

## .env リファレンス

| キー | 既定 | 説明 |
|---|---|---|
| `OLLAMA_CHAT_MODEL` | qwen2.5:7b | 問い生成用。指示追従が安定したモデル推奨 |
| `OLLAMA_EMBED_MODEL` | nomic-embed-text | 意味的類似の埋め込み |
| `VAULT_PATH` | (空) | 起動時に UI へプリセットする Vault パス |
| `EXCERPT_CHARS` | 600 | 埋め込みに使う本文冒頭の文字数 |
| `EMBED_BATCH` | 16 | 埋め込みバッチサイズ（16GB RAM 向け） |
| `GAP_TOP_K` | 30 | 表示する盲点の最大数 |
| `GAP_MIN_SIM` | 0.55 | 盲点と見なす意味類似の下限 |

## 制限事項

- コミュニティ検出は Louvain（Leiden の refinement はなし）。必要なら
  `igraph + leidenalg` に差し替え可能な構造にしてある
- 埋め込みは本文冒頭 `EXCERPT_CHARS` 文字のみ（長文ノートの後半は反映されない）
- タグ (#tag) やフロントマターのリンクは現状グラフに含めない
- 埋め込みキャッシュは `backend/.embed_cache.json`（ノート名+本文のハッシュキー。
  ノートを編集すると該当分だけ再計算される）

## ライセンス

MIT License
