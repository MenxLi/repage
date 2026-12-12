from __future__ import annotations

import argparse
import os
import shutil
import tempfile
import asyncio
import contextlib
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from xun import Agent, ToolBox, WebDisplay, Workspace, load_env

load_env()

HERE = Path(__file__).parent


def init_workspace() -> tuple[Path, bool]:
    override = os.environ.get("REPAGE_WORKDIR", "").strip()
    ws, ephemeral = (Path(override), False) if override else (
        Path(tempfile.mkdtemp(prefix="repage-")), True)
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "index.html").write_text((HERE / "starter" / "index.html").read_text(encoding="utf-8"), encoding="utf-8")
    (ws / "AGENTS.md").write_text((HERE / "AGENTS.template.md").read_text(encoding="utf-8"), encoding="utf-8")
    return ws, ephemeral


WORKSPACE, _ephemeral = init_workspace()
print(f"[repage] workspace: {WORKSPACE}", flush=True)

# ── 工具集 ──────────────────────────────────────────────────────
# system(时间/睡眠) + fs(读写/查找文件) + patch(apply_patch 局部修改)
# + search(web 搜索，经浏览器子代理) + browser(web 浏览) + 子代理工具。
toolbox = (
    ToolBox()
    .with_defaults("system", "fs", "patch", "search", "browser")
    .with_subagent_provider()
)

display = WebDisplay(expose_files=False)

agent = Agent(
    name="repage",
    toolbox=toolbox,
    display=display,
    workspace=Workspace(workdir=WORKSPACE),
).initialize()


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    display._attach(asyncio.get_running_loop())
    try:
        yield
    finally:
        display._detach()
        if _ephemeral:
            shutil.rmtree(WORKSPACE, ignore_errors=True)   # 服务结束销毁临时工作区
            print(f"[repage] workspace destroyed: {WORKSPACE}", flush=True)


app = FastAPI(title="repage", docs_url=None, redoc_url=None, lifespan=lifespan)
app.include_router(display.build_routes())   # /ws, /api/events, /api/agents, /api/steering/...


@app.get("/api/site")
async def site() -> dict:
    pages = sorted(str(q.relative_to(WORKSPACE)) for q in WORKSPACE.rglob("*.html"))
    return {"entry": "index.html", "pages": pages}


@app.get("/")
async def index() -> HTMLResponse:
    return HTMLResponse((HERE / "shell.html").read_text(encoding="utf-8"))


# workspace 直接做 static file serve：用户页面全部从这里加载
app.mount("/page", StaticFiles(directory=WORKSPACE, html=True), name="page")


@app.middleware("http")
async def _page_cors(request: Request, call_next):
    # 沙箱页面为不透明 origin，/page/** 放开 CORS 供其读取工作区文件
    response = await call_next(request)
    if request.url.path.startswith("/page/"):
        response.headers["Access-Control-Allow-Origin"] = "*"
    return response


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="repage server")
    parser.add_argument("--port", type=int, default=18900, help="listen port (default: 18900)")
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port)