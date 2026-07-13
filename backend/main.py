"""盲点マップ API サーバー。

uvicorn main:app --host 0.0.0.0 --port 8100 --reload
（LightRAG アプリと同時起動できるようデフォルトポートは 8100 を推奨）
"""
from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import analyzer
import config

app = FastAPI(title="盲点マップ — Vault Gap Map")

_STATIC = os.path.join(os.path.dirname(__file__), "static")


class LoadRequest(BaseModel):
    path: str = Field(..., description="Obsidian Vault のディレクトリパス")


class GapRequest(BaseModel):
    top_k: int = Field(default=0, ge=0, le=100)


class QuestionRequest(BaseModel):
    pairs: list[tuple[str, str]] = Field(..., min_length=1, max_length=10)


class BridgeRequest(BaseModel):
    a: str
    b: str


@app.get("/")
async def index():
    return FileResponse(os.path.join(_STATIC, "index.html"))


@app.get("/api/health")
async def health():
    ollama_ok = False
    try:
        import ollama
        client = ollama.AsyncClient(host=config.OLLAMA_BASE_URL)
        await client.list()
        ollama_ok = True
    except Exception:
        pass
    return {
        "status": "ok",
        "ollama": ollama_ok,
        "chat_model": config.OLLAMA_CHAT_MODEL,
        "embed_model": config.OLLAMA_EMBED_MODEL,
        "vault_loaded": analyzer.state.loaded,
        "default_vault": config.VAULT_PATH,
    }


@app.post("/api/vault/load")
async def vault_load(req: LoadRequest):
    path = req.path.strip().strip('"')
    if not path:
        raise HTTPException(400, "Vault パスが空です")
    try:
        stats = analyzer.build(path)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Vault 読み込み失敗: {type(e).__name__}: {e}")
    return {"stats": stats, "graph": analyzer.graph_payload()}


@app.get("/api/graph")
async def graph():
    if not analyzer.state.loaded:
        raise HTTPException(400, "Vault が読み込まれていません")
    return analyzer.graph_payload()


@app.get("/api/keystones")
async def keystones():
    if not analyzer.state.loaded:
        raise HTTPException(400, "Vault が読み込まれていません")
    return {"keystones": analyzer.keystones(20)}


@app.post("/api/gaps")
async def gaps(req: GapRequest):
    if not analyzer.state.loaded:
        raise HTTPException(400, "Vault が読み込まれていません")
    result = await analyzer.detect_gaps(req.top_k or None)
    return result


@app.post("/api/questions")
async def questions(req: QuestionRequest):
    if not analyzer.state.loaded:
        raise HTTPException(400, "Vault が読み込まれていません")
    results = await analyzer.generate_questions(req.pairs)
    return {"results": results}


@app.post("/api/bridge_note")
async def bridge_note(req: BridgeRequest):
    """ギャップペアから「つなぐノート」を生成して Vault に保存する。"""
    if not analyzer.state.loaded:
        raise HTTPException(400, "Vault が読み込まれていません")
    title, body, used_llm = await analyzer.generate_bridge(req.a, req.b)
    try:
        fname = analyzer.save_bridge_note(title, body, req.a, req.b)
    except Exception as e:
        raise HTTPException(500, f"保存失敗: {type(e).__name__}: {e}")
    return {"file": fname, "title": title, "llm": used_llm}
