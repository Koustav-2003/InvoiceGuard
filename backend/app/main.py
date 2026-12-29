"""Local REST API. The worker is intentionally absent from the API lifecycle."""
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import pymupdf
from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.responses import Response
from starlette.requests import Request

from .config import ALLOWED, MAX_FILE_BYTES, MAX_PAGES, ROOT, Settings
from .models import ReviewRequest
from .store import Conflict, Missing, Store


def create_app(settings=None):
    settings = settings or Settings()
    store = Store(settings)

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        yield

    app = FastAPI(title="InvoiceGuard API", version="1.0", lifespan=lifespan)

    # No external deployment: origin/host checks reduce accidental cross-site browser use.
    @app.middleware("http")
    async def local_browser_guard(request: Request, call_next):
        host = request.headers.get("host", "").split(":")[0].lower()
        if host not in {"localhost", "127.0.0.1", "testserver"}:
            return Response("Local use only.", status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{request.headers.get('host')}":
            return Response("Cross-origin browser requests are disabled.", status_code=403)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "ok", "simulation": True}

    @app.get("/dashboard")
    def dashboard():
        return {"invoices": store.invoices(), "orders": store.orders(),
                "ledger": store.ledger(), "worker": store.status()}

    @app.get("/invoices")
    def invoices():
        return store.invoices()

    @app.get("/purchase-orders")
    def orders():
        return store.orders()

    @app.get("/ledger")
    def ledger():
        return store.ledger()

    @app.get("/worker")
    def worker():
        return store.status()

    @app.get("/audit")
    def audit(limit: int = Query(200, ge=1, le=1000), invoice_id: int | None = None):
        return store.history(limit, invoice_id)

    @app.post("/invoices", status_code=202)
    def upload(file: UploadFile = File(...)):
        try:
            data = file.file.read(MAX_FILE_BYTES + 1)
            return store.ingest(file.filename or "", data, "upload")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            file.file.close()

    @app.post("/samples", status_code=202)
    def samples():
        return [store.ingest(p.name, p.read_bytes(), "sample")
                for p in sorted((ROOT / "sample_invoices").iterdir())
                if p.is_file() and p.suffix.lower() in ALLOWED]

    def source(id_):
        try:
            return store.source(id_)
        except Missing as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/invoices/{id_}/source")
    def download(id_: int):
        name, data = source(id_)
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
                                 "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @app.get("/invoices/{id_}/preview")
    def preview(id_: int):
        name, data = source(id_)
        if Path(name).suffix.lower() == ".pdf":
            try:
                with pymupdf.open(stream=data, filetype="pdf") as pdf:
                    if pdf.needs_pass or not 1 <= len(pdf) <= MAX_PAGES:
                        raise ValueError()
                    return {"kind": "pdf", "pages": len(pdf), "filename": name}
            except Exception:
                raise HTTPException(422, "PDF preview unavailable. Download the original.")
        return {"kind": "text", "text": data.decode("utf-8-sig", errors="replace")[:60000], "filename": name}

    @app.get("/invoices/{id_}/pages/{page}")
    def image(id_: int, page: int):
        name, data = source(id_)
        if Path(name).suffix.lower() != ".pdf":
            raise HTTPException(400, "Not a PDF.")
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass or len(pdf) > MAX_PAGES or not 1 <= page <= len(pdf):
                    raise ValueError()
                p = pdf[page - 1]
                scale = min(2, 1400 / max(p.rect.width, p.rect.height, 1))
                return Response(p.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png"),
                                media_type="image/png")
        except Exception:
            raise HTTPException(422, "Could not render that PDF page.")

    def review(id_, body, action):
        try:
            return {"id": id_, "status": store.review_action(id_, body, action)}
        except Missing as exc:
            raise HTTPException(404, str(exc)) from exc
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/invoices/{id_}/approve")
    def approve(id_: int, body: ReviewRequest):
        return review(id_, body, "approve")

    @app.post("/invoices/{id_}/reject")
    def reject(id_: int, body: ReviewRequest):
        return review(id_, body, "reject")

    return app


app = create_app()
