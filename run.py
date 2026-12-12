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
import httpx
import ipaddress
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

toolbox = (
    ToolBox()
    .with_defaults("system", "fs", "patch", "search", "browser")
    .with_subagent_provider()
)


def _url_blocked(url: str) -> bool:
    """非 http(s) 或指向内网/本机的地址视为不安全。"""
    p = httpx.URL(url)
    if p.scheme not in ("http", "https"):
        return True
    try:
        ip = ipaddress.ip_address(p.host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return p.host in ("localhost",) or p.host.endswith(".local")


def _download_name(url: str, resp: httpx.Response) -> str:
    """文件名优先级：URL 路径 → Content-Disposition → download。"""
    cd = resp.headers.get("content-disposition", "")
    cd_name = cd.split("filename=")[-1].split(";")[0].strip().strip('"') if "filename=" in cd else ""
    return _safe_name(urllib.parse.unquote(httpx.URL(url).path.rsplit("/", 1)[-1]) or cd_name or "download")


@toolbox.tool
def download_file(url: str) -> str:
    """Download a text or image file from the web into the workspace.
    Saves under downloads/ and returns the relative path. Internal/loopback
    addresses and non-http(s) schemes are rejected."""
    if _url_blocked(url):
        return "拒绝：只支持公网 http/https 地址，不允许内网/本机"
    target = None
    try:
        # 重定向逐跳手动跟随：每跳重新过安全检查
        with httpx.Client(timeout=30) as client:
            for _ in range(6):
                resp = client.send(client.build_request("GET", url), stream=True)
                if not resp.is_redirect:
                    break
                resp.close()
                url = str(resp.url.join(resp.headers["location"]))
                if _url_blocked(url):
                    return "拒绝：重定向指向内网/非 http(s) 地址"
            else:
                return "下载失败：重定向过多"
            resp.raise_for_status()
            name = _download_name(url, resp)
            _check_type(name, resp.headers.get("content-type", ""))
            dest_dir = WORKSPACE / "downloads"
            dest_dir.mkdir(exist_ok=True)
            target = _dedup(dest_dir / name)
            size = 0
            try:
                with target.open("wb") as out:
                    for chunk in resp.iter_bytes(UPLOAD_CHUNK):
                        size += len(chunk)
                        if size > UPLOAD_MAX:
                            raise ValueError(f"超过上限 {UPLOAD_MAX // (1024 * 1024)}MB")
                        out.write(chunk)
            finally:
                resp.close()
    except Exception as e:
        if target:
            target.unlink(missing_ok=True)
        return f"下载失败：{e}"
    return f"已下载到 downloads/{target.name}（{size} 字节），可用 read_file 读取"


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
            shutil.rmtree(WORKSPACE, ignore_errors=True)
            print(f"[repage] workspace destroyed: {WORKSPACE}", flush=True)


app = FastAPI(title="repage", docs_url=None, redoc_url=None, lifespan=lifespan)
app.include_router(display.build_routes())


@app.get("/api/site")
async def site() -> dict:
    pages = sorted(str(q.relative_to(WORKSPACE)) for q in WORKSPACE.rglob("*.html"))
    return {"entry": "index.html", "pages": pages}


# 上传与下载共用：仅存盘；只收文本与图片（无 shell，二进制处理不了）
UPLOAD_MAX = int(os.environ.get("REPAGE_UPLOAD_MAX", 50 * 1024 * 1024))
UPLOAD_CHUNK = 1 << 20

# octet-stream/空 MIME 时的扩展名回退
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
            target.unlink(missing_ok=True)
            raise
        saved.append({"name": target.name, "size": size,
                      "url": f"/page/uploads/{urllib.parse.quote(target.name)}"})
    return JSONResponse(status_code=201, content={"files": saved})


@app.get("/")
async def index() -> HTMLResponse:
    return HTMLResponse((HERE / "shell.html").read_text(encoding="utf-8"))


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