"""Serverless (Vercel) start-up: safe defaults and a writable demo database.

Called before the settings and database are first used, from `app/main.py`
when the VERCEL environment variable is present and from `api/index.py`, so
it works whichever file Vercel uses as the entry point. Values set in the
Vercel project settings always win over these defaults.
"""
from __future__ import annotations

import gzip
import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.gettempdir())  # /tmp on Vercel: the only writable directory
_done = False


def prepare() -> None:
    global _done
    if _done:
        return
    _done = True
    os.environ.setdefault("HS_ENVIRONMENT", "demo")
    os.environ.setdefault("HS_COOKIE_SECURE", "true")
    os.environ.setdefault("HS_KB_DIR", str(TMP / "hs-kb"))
    os.environ.setdefault("HS_EMBEDDING_MODEL", "")   # keyword retrieval; no model download
    os.environ.setdefault("HS_STT_MODEL", "")         # Whisper is too large for a serverless function
    os.environ.setdefault("HS_SLM_RUNTIME", "ollama" if os.environ.get("HS_SLM_URL") else "none")
    os.environ.setdefault("HS_SHOW_DEMO_NOTICES", "false")  # no yellow demo banners; set "true" in Vercel to show them

    # Vercel's Neon / Postgres integration sets DATABASE_URL or POSTGRES_URL as postgres://...
    pg = os.environ.get("HS_DATABASE_URL") or os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if pg and pg.startswith(("postgres://", "postgresql://")):
        os.environ["HS_DATABASE_URL"] = "postgresql+psycopg://" + pg.split("://", 1)[1]
    if not os.environ.get("HS_DATABASE_URL"):
        # Each instance unpacks its own copy, so sessions must survive moving between
        # instances (signed ticket cookie) and should last until the user signs out.
        os.environ.setdefault("HS_PORTABLE_SESSIONS", "true")
        os.environ.setdefault("HS_SESSION_TTL_MINUTES", str(7 * 24 * 60))
        os.environ.setdefault("HS_ADMIN_SESSION_TTL_MINUTES", str(7 * 24 * 60))
        db_path = TMP / "hamar_shiksha_demo.db"
        if not db_path.exists():
            part = TMP / f"hamar_shiksha_demo.{os.getpid()}.part"
            with gzip.open(ROOT / "deploy" / "demo.db.gz", "rb") as src, open(part, "wb") as dst:
                shutil.copyfileobj(src, dst)
            part.replace(db_path)  # atomic: a concurrent request never sees a half-written file
        os.environ["HS_DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.chdir(TMP)  # writable; a developer .env in the project folder is not read here


class VercelPathMiddleware:
    """vercel.json rewrites every request to /api/index?__path=/<original path>.
    Put the original path back before routing (other query parameters are kept).
    Tolerates the different ways a platform may present a rewritten URL."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from urllib.parse import parse_qsl, urlencode, urlsplit

        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        query = scope.get("query_string", b"").decode("latin-1")
        if "?" in path:  # some adapters leave the query inside the path
            path, _, extra = path.partition("?")
            query = "&".join(q for q in (query, extra) if q)
        if "://" in path:  # absolute URL in the path
            u = urlsplit(path)
            path, query = u.path, "&".join(q for q in (query, u.query) if q)
        pairs = parse_qsl(query, keep_blank_values=True)
        orig = next((v for k, v in pairs if k == "__path"), None)
        if orig is not None:
            path = "/" + orig.lstrip("/")
        elif path.rstrip("/") in ("/api/index", "/api/index.py", "/api"):
            path = "/"
        elif path.startswith("/api/index/"):
            path = path[len("/api/index"):]
        rest = urlencode([(k, v) for k, v in pairs if k != "__path"])
        scope = {**scope, "path": path, "raw_path": path.encode(), "query_string": rest.encode(), "root_path": ""}
        await self.app(scope, receive, send)
