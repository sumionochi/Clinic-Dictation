"""FastAPI app for the Clinic Dictation sidecar.

Electron starts this with uvicorn on 127.0.0.1 and a random port, and passes a
per-launch token in SIDECAR_TOKEN. Every request must carry that token, so
other programs on the machine (or a web page probing localhost) cannot read
anything from it.
"""

import asyncio
import hashlib
import json
import os
import secrets
import signal
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from clinic_sidecar import __version__, engines
from clinic_sidecar.agents.llm import LLM, OllamaLLM
from clinic_sidecar.consent import Conflict, ConsentService, NotFound
from clinic_sidecar.db import Database
from clinic_sidecar.demo import seed_demo_consultation
from clinic_sidecar.diarizer import Diarizer
from clinic_sidecar.fhir.validator import ValidationReport, validate
from clinic_sidecar.record import RecordService
from clinic_sidecar.recording import RecordingService
from clinic_sidecar.routes_consent import router as consent_router
from clinic_sidecar.routes_record import router as record_router
from clinic_sidecar.routes_recording import router as recording_router
from clinic_sidecar.transcriber import Transcriber, TranscriptionWorker

TOKEN_ENV = "SIDECAR_TOKEN"
DATA_DIR_ENV = "CLINIC_DATA_DIR"
# Set by Electron only when running from source (npm run dev): enables /dev routes.
DEV_ENV = "CLINIC_DEV"
PARENT_CHECK_S = 2.0
# Set by Electron, which holds our stdin open for as long as it runs.
PARENT_PIPE_ENV = "CLINIC_PARENT_PIPE"


def _shut_down() -> None:
    # On macOS and Linux this lets uvicorn stop cleanly; on Windows it ends the process.
    os.kill(os.getpid(), signal.SIGTERM)


def _exit_when_stdin_closes() -> None:
    """If Electron dies without stopping us (crash, force quit), the pipe it holds
    open on our stdin closes. Shut down instead of lingering in the background with
    audio data. Works on every platform; Electron also closes it to stop us."""
    try:
        sys.stdin.buffer.read()  # returns at end of file, i.e. when the pipe closes
    except (OSError, ValueError):
        pass
    _shut_down()


async def _exit_when_orphaned(parent_pid: int) -> None:
    """Fallback without the pipe (macOS/Linux only): an orphaned process gets a new
    parent pid. Windows never re-parents, so this cannot work there."""
    while True:
        await asyncio.sleep(PARENT_CHECK_S)
        if os.getppid() != parent_pid:
            _shut_down()
            return


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    watcher = None
    if os.environ.get(PARENT_PIPE_ENV) == "1":
        threading.Thread(target=_exit_when_stdin_closes, name="parent-pipe", daemon=True).start()
    elif app.state.watch_parent and sys.platform != "win32":
        watcher = asyncio.create_task(_exit_when_orphaned(os.getppid()))
    yield
    if watcher:
        watcher.cancel()
    app.state.worker.shutdown()



def _authorise(given: str, token: str, clients: dict[str, str] | None) -> str | None:
    """Name of the caller, or None. Compares in constant time either way."""
    if clients:
        digest = hashlib.sha256(given.encode()).hexdigest()
        return next((name for h, name in clients.items() if secrets.compare_digest(h, digest)), None)
    return "app" if token and secrets.compare_digest(given, token) else None


class AccessLog:
    """Server mode: who called what, one JSON line per request. Routes carry session
    ids only, never names or medical content."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, client: str | None, method: str, route: str, status: int) -> None:
        line = json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), "client": client,
                           "method": method, "route": route, "status": status})
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

def create_app(
    token: str | None = None,
    data_dir: Path | None = None,
    transcriber: Transcriber | None = None,
    diarizer: Diarizer | None = None,
    llm_factory: Callable[[], LLM] | None = None,
    validator: Callable[[dict], ValidationReport] | None = None,
    dev: bool | None = None,
    watch_parent: bool = True,
    clients: dict[str, str] | None = None,
) -> FastAPI:
    """`clients` (server mode, see serve.py) maps SHA-256 hashes of workstation keys to
    workstation names; without it, the single per-launch `token` from Electron is used."""
    token = token if token is not None else os.environ.get(TOKEN_ENV, "")
    if not token and not clients:
        raise RuntimeError(f"{TOKEN_ENV} must be set; the sidecar never runs without auth")
    if data_dir is None:
        if not os.environ.get(DATA_DIR_ENV):
            raise RuntimeError(f"{DATA_DIR_ENV} must be set to the folder for local data")
        data_dir = Path(os.environ[DATA_DIR_ENV])
    if dev is None:
        dev = os.environ.get(DEV_ENV) == "1"

    app = FastAPI(
        title="Clinic Dictation sidecar",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan,
    )
    started_at = time.monotonic()
    app.state.watch_parent = watch_parent
    db = Database(data_dir)
    app.state.consent = ConsentService(db)
    app.state.worker = TranscriptionWorker()
    live_transcriber = None
    app.state.speech = None
    if transcriber is None or diarizer is None:
        speech = engines.choose()
        engines.go_offline_if_cached(speech)
        built_final, built_live, built_diarizer = engines.build(speech)
        app.state.speech = speech.describe()
        if transcriber is None:
            transcriber, live_transcriber = built_final, built_live
        diarizer = diarizer or built_diarizer
    app.state.recordings = RecordingService(
        db,
        data_dir,
        app.state.consent,
        transcriber,
        diarizer,
        app.state.worker,
        live_transcriber=live_transcriber,
    )
    app.state.records = RecordService(
        db, app.state.consent, app.state.recordings, llm_factory or OllamaLLM, validator or validate
    )
    app.include_router(consent_router)
    app.include_router(recording_router)
    app.include_router(record_router)

    if dev:

        @app.post("/dev/demo-session")
        def demo_session() -> dict[str, str]:
            """A synthetic consultation with a drafted record, for demos and screenshots."""
            return {"session_id": seed_demo_consultation(db, app.state.consent, app.state.records)}

    @app.exception_handler(NotFound)
    async def not_found(_request: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, exc: Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    access_log = AccessLog(data_dir / "access.log") if clients else None

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        auth = request.headers.get("authorization", "")
        scheme, _, given = auth.partition(" ")
        client = _authorise(given, token, clients) if scheme.lower() == "bearer" else None
        if client is None:
            if access_log:
                access_log.write(None, request.method, request.url.path, 401)
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        response = await call_next(request)
        if access_log:
            access_log.write(client, request.method, request.url.path, response.status_code)
        return response

    @app.get("/health")
    async def health() -> dict[str, str | float | dict | None]:
        return {
            "status": "ok",
            "service": "clinic-sidecar",
            "version": __version__,
            "uptime_s": round(time.monotonic() - started_at, 1),
            "speech": app.state.speech,
        }

    return app
