"""Loopback dashboard with background measurements and local SQLite history."""

import json
import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .analysis import analyze
from .config import AppConfig
from .llm import LLMBackend, explain
from .measurement import run_diagnostics
from .models import RunResult


class MeasureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["demo", "measured"]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=400)


def dashboard_header(x_netdoctor: Literal["dashboard"] = Header()) -> None:
    """Require a non-simple browser header on state-changing requests."""


def create_app(
    config: AppConfig,
    history: Path,
    *,
    measured_scope: str = "network",
    allow_measurement: bool = False,
    backend: LLMBackend | None = None,
    measure: Callable = run_diagnostics,
) -> FastAPI:
    lock = Lock()
    ai_slot = Lock()
    active: dict | None = None

    def connect():
        return closing(sqlite3.connect(history))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        history.parent.mkdir(parents=True, exist_ok=True)
        with connect() as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS runs "
                "(id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
        with ThreadPoolExecutor(max_workers=1) as worker:
            app.state.worker = worker
            yield

    app = FastAPI(title="NetDoctor", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def perform(run_id: str, mode: str) -> None:
        def progress(current: int, total: int) -> None:
            with lock:
                active.update(current=current, total=total)

        try:
            scope = measured_scope if mode == "measured" else "demo"
            result = (
                measure(config, progress=progress) if mode == "measured"
                else RunResult.demo(config.target.name, config.target.host, config.repetitions)
            )
            result = replace(result, run_id=run_id, analysis=analyze(result), schema_version="1.2")
            payload = result.to_dict()
            payload["scope"] = scope
            if scope in {"loopback", "demo"}:
                payload["analysis"]["uncertainty"] += (
                    " 로컬 테스트 또는 예시 결과는 실제 인터넷 품질 평가에 사용할 수 없습니다."
                )
            with connect() as db, db:
                db.execute("INSERT INTO runs VALUES (?, ?)", (run_id, json.dumps(payload)))
                db.execute("DELETE FROM runs WHERE rowid NOT IN "
                           "(SELECT rowid FROM runs ORDER BY rowid DESC LIMIT 50)")
            with lock:
                active.update(status="complete", current=config.repetitions)
        except Exception:
            logging.getLogger(__name__).exception("Dashboard measurement failed")
            with lock:
                active.update(status="failed")

    def saved(run_id: str) -> dict:
        with connect() as db:
            row = db.execute("SELECT payload FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "저장된 진단 결과가 없습니다.")
        return json.loads(row[0])

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).with_name("web") / "index.html")

    @app.get("/dashboard.js")
    def script():
        return FileResponse(Path(__file__).with_name("web") / "dashboard.js")

    @app.get("/api/settings")
    def settings():
        return {"target": config.target.name, "repetitions": config.repetitions,
                "allow_measurement": allow_measurement, "llm_available": backend is not None}

    @app.post("/api/measure", status_code=202, dependencies=[Depends(dashboard_header)])
    def start(request: MeasureRequest):
        nonlocal active
        if request.mode == "measured" and not allow_measurement:
            raise HTTPException(400, "실측을 하려면 서버에 측정 설정을 지정하세요.")
        with lock:
            if active and active["status"] == "running":
                raise HTTPException(409, "측정이 진행 중입니다.")
            run_id = str(uuid4())
            active = {"run_id": run_id, "status": "running", "current": 0,
                      "total": config.repetitions}
            app.state.worker.submit(perform, run_id, request.mode)
            return active.copy()

    @app.get("/api/runs")
    def history_list():
        with connect() as db:
            rows = db.execute("SELECT payload FROM runs ORDER BY rowid DESC LIMIT 20").fetchall()
        fields = ("run_id", "mode", "scope", "target_name", "started_at")
        return [{key: run[key] for key in fields} for (raw,) in rows for run in [json.loads(raw)]]

    @app.get("/api/runs/{run_id}")
    def run(run_id: str):
        with lock:
            if active and active["run_id"] == run_id and active["status"] != "complete":
                return active.copy()
        return {"status": "complete", "result": saved(run_id)}

    @app.get("/api/runs/{run_id}/analysis")
    def analysis(run_id: str):
        return saved(run_id)["analysis"]

    def generate(run_id: str, question: str | None = None):
        result = saved(run_id)
        if not ai_slot.acquire(blocking=False):
            raise HTTPException(429, "다른 AI 요청이 진행 중입니다.")
        try:
            return explain(result, backend, question)
        finally:
            ai_slot.release()

    @app.post("/api/runs/{run_id}/explanation", dependencies=[Depends(dashboard_header)])
    def explanation(run_id: str):
        return generate(run_id)

    @app.post("/api/runs/{run_id}/ask", dependencies=[Depends(dashboard_header)])
    def ask(run_id: str, request: AskRequest):
        question = request.question.strip()
        if not question:
            raise HTTPException(422, "질문을 입력하세요.")
        return generate(run_id, question)

    return app
