"""HTTP application: wiring only. Thin on purpose: routes parse, call `service/`, and return JSON.

  routes/webhook.py     inbound WhatsApp events (202 + queue)
  routes/reporting.py   funnel, report, conversations
  routes/supervisor.py  reassign, close, executive reply, deactivate, sweep
  routes/simulator.py   chat simulator (with streaming) and sample replay
  routes/loadtest.py    simulated webinar burst on a throwaway database
  dispatcher.py         per-contact event queues
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from leads_agent.api.dispatcher import Dispatcher
from leads_agent.api.routes import loadtest, reporting, simulator, supervisor, webhook
from leads_agent.config import Settings, get_settings
from leads_agent.llm.client import LLMClient, build_client
from leads_agent.service.process_event import Ctx
from leads_agent.store.repo import Repo, seed

STATIC = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None, repo: Repo | None = None, llm: LLMClient | None = None) -> FastAPI:
    settings = settings or get_settings()
    ctx = Ctx(repo or Repo(settings.db_path), llm or build_client(settings), settings)
    seed(ctx.repo, settings.data_dir)  # idempotent: the app is usable on first start
    dispatcher = Dispatcher(ctx)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        dispatcher.start()
        yield
        dispatcher.stop()

    app = FastAPI(title="Alliance leads agent", lifespan=lifespan)
    app.state.ctx = ctx
    app.state.dispatcher = dispatcher
    app.state.loadtest = {"status": "idle"}
    for module in (webhook, reporting, supervisor, simulator, loadtest):
        app.include_router(module.router)

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    return app
