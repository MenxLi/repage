from __future__ import annotations

import argparse
import os
import shutil
import tempfile
import asyncio
import contextlib
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import urllib.parse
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


# ── 文件上传：仅存盘，不触发 Agent；只收文本与图片（无 shell，二进制处理不了） ──
UPLOAD_MAX = int(os.environ.get("REPAGE_UPLOAD_MAX", 50 * 1024 * 1024))
UPLOAD_CHUNK = 1 << 20

# octet-stream/空 MIME 时的扩展名回退（浏览器常对 .md/.yaml 等给出 octet-stream）
ALLOWED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif",
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".log", ".html", ".htm",
    ".css", ".js", ".mjs", ".ts", ".py", ".sh", ".sql", ".rst", ".tex",
}
TEXT_MIMES = {"text/*", "application/json", "application/xml",
              "application/javascript", "application/yaml", "application/x-yaml"}


def _safe_name(raw: str) -> str:
    name = Path((raw or "").replace("\\", "/")).name.strip()
    if not name or name.startswith(".") or any(ord(c) < 32 for c in name):
        raise HTTPException(400, f"非法文件名: {raw!r}")
    return name


def _check_type(name: str, mime: str) -> None:
    mime = (mime or "").split(";")[0].strip().lower()
    if mime.startswith("text/") or mime.startswith("image/") or mime in TEXT_MIMES:
        return
    if mime in ("application/octet-stream", "") and Path(name).suffix.lower() in ALLOWED_EXTENSIONS:
        return
    raise HTTPException(415, f"只支持文本与图片文件，收到 {name}（{mime or '未知类型'}）")


def _dedup(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 1000):
        cand = dest.with_name(f"{stem}_{i}{suffix}")
        if not cand.exists():
            return cand
    raise HTTPException(409, "同名文件过多，无法保存")


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(..., alias="file")) -> JSONResponse:
    if not files:
        raise HTTPException(400, "未提供文件（multipart 字段名 file）")
    dest_dir = WORKSPACE / "uploads"
    dest_dir.mkdir(exist_ok=True)
    saved = []
    for f in files:
        name = _safe_name(f.filename or "")
        _check_type(name, f.content_type or "")
        target = _dedup(dest_dir / name)
        size = 0
        try:
            with target.open("wb") as out:
                while chunk := await f.read(UPLOAD_CHUNK):
                    size += len(chunk)
                    if size > UPLOAD_MAX:
                        raise HTTPException(413, f"{name} 超过上限 {UPLOAD_MAX // (1024 * 1024)}MB")
                    out.write(chunk)
        except BaseException:
            target.unlink(missing_ok=True)   # 中断/超限：清掉半成品
            raise
        saved.append({"name": target.name, "size": size,
                      "url": f"/page/uploads/{urllib.parse.quote(target.name)}"})
    return JSONResponse(status_code=201, content={"files": saved})


@app.get("/")
async def index() -> HTMLResponse:
    return HTMLResponse((HERE / "shell.html").read_text(encoding="utf-8"))


# workspace 直接做 static file serve：用户页面全部从这里加载
app.mount("/page", StaticFiles(directory=WORKSPACE, html=True), name="page")


@app.middleware("http")
async def _page_cors(request: Request, call_next):
    # 沙箱页面为不透明 origin（origin: null），放开 CORS 供其读文件/上传
    response = await call_next(request)
    if request.url.path.startswith("/page/") or request.url.path == "/api/upload":
        response.headers["Access-Control-Allow-Origin"] = "*"
    return response


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="repage server")
    parser.add_argument("--port", type=int, default=18900, help="listen port (default: 18900)")
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port)