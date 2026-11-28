from collections.abc import Mapping
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from starlette.concurrency import run_in_threadpool

from .database import SESSION_LIFETIME, ProviderMismatch, Store, WebhookInProgress, can_transition, public_payment
from .gateway import GatewayError, get_gateway
from .models import WORKSHOPS, Payment, PaymentInput, Simulation, Workshop


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
COOKIE = "luz_session"
WEBHOOK_PATH = "/api/webhooks/pagsmile"
WEBHOOK_LIMIT = 32 * 1024
UNCERTAIN = "O gateway ainda não confirmou a criação. Consulte o status deste pedido antes de tentar novamente."
STATUSES = {"paid", "pending", "failed", "expired", "cancelled", "refunded"}


def apply_gateway_result(store, row, result):
    status = "cancelled" if result.status == "canceled" else result.status
    if status not in STATUSES:
        raise GatewayError("O gateway retornou um status desconhecido.", uncertain=True)
    if status in {"paid", "refunded"} or result.amount_cents is not None or result.currency is not None:
        if (result.amount_cents, result.currency) != (row["amount_cents"], "BRL"):
            raise GatewayError("O valor ou a moeda do gateway diverge do pedido.", uncertain=True)
    try:
        return store.update(
            row["id"], status, provider_id=result.provider_id, checkout_url=result.checkout_url
        )
    except ProviderMismatch as error:
        raise GatewayError("O identificador da transação diverge do pedido.", uncertain=True) from error


def create_app(database_path: Path | str | None = None, gateway=None) -> FastAPI:
    load_dotenv(ROOT / ".env", override=False)
    store = Store(Path(database_path or os.getenv("DATABASE_PATH") or ROOT / "data" / "payments.sqlite3"))

    @asynccontextmanager
    async def lifespan(application):
        store.initialize()
        application.state.gateway = gateway if gateway is not None else get_gateway()
        yield

    api = FastAPI(
        title="Luz de Rua",
        description="Inscrições em oficinas de fotografia. A sessão anônima é aberta em GET /api/config.",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )

    @api.middleware("http")
    async def response_headers(request: Request, call_next):
        origin = request.headers.get("origin")
        unsafe = request.method not in {"GET", "HEAD", "OPTIONS"}
        if unsafe and origin and request.url.path != WEBHOOK_PATH:
            try:
                parsed = urlsplit(origin)
                same_origin = (parsed.scheme, parsed.netloc) == (request.url.scheme, request.url.netloc)
            except ValueError:
                same_origin = False
            if not same_origin:
                return JSONResponse({"detail": "Origem da requisição inválida."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if response.headers.get("content-type", "").split(";")[0] == "text/html":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'"
            )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid_data(request: Request, error: RequestValidationError):
        messages = {
            "customer_name": "Informe um nome válido, de 2 a 80 caracteres.",
            "customer_email": "Informe um endereço de e-mail válido.",
            "workshop_id": "Selecione uma oficina válida.",
            "Idempotency-Key": "Envie uma chave de idempotência UUID v4.",
        }
        field = error.errors()[0]["loc"][-1]
        return JSONResponse(status_code=422, content={"detail": messages.get(field, "Dados da requisição inválidos.")})

    @api.exception_handler(sqlite3.Error)
    async def storage_error(request: Request, error: sqlite3.Error):
        return JSONResponse(status_code=503, content={"detail": "O banco está indisponível. Tente novamente em instantes."})

    def open_session(request, response):
        if store.session_id(request.cookies.get(COOKIE)):
            return
        response.set_cookie(
            COOKIE, store.open_session(), max_age=SESSION_LIFETIME, httponly=True,
            samesite="lax", secure=request.url.scheme == "https" or os.getenv("COOKIE_SECURE") == "1",
        )

    def session(request):
        active = store.session_id(request.cookies.get(COOKIE))
        if not active:
            raise HTTPException(status_code=401, detail="Sessão expirada. Recarregue a página para continuar.")
        return active

    def find_owned(request, reference):
        row = store.owned(session(request), reference)
        if row is None:
            raise HTTPException(status_code=404, detail="Pedido não encontrado nesta sessão.")
        return row

    def sync(gw, row):
        try:
            return apply_gateway_result(store, row, gw.get_payment(row["id"]))
        except GatewayError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @api.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC / "index.html")

    @api.get("/docs", include_in_schema=False)
    @api.get("/redoc", include_in_schema=False)
    def api_reference():
        return FileResponse(STATIC / "api-docs.html")

    @api.get("/healthz", tags=["Serviço"])
    def health():
        with store.connection() as db:
            db.execute("SELECT 1 FROM payments LIMIT 1").fetchone()
        return {"status": "ok"}

    @api.get("/api/config", tags=["Catálogo"])
    def config(request: Request, response: Response):
        open_session(request, response)
        gw = request.app.state.gateway
        return {"mode": gw.mode, "gateway": gw.name}

    @api.get("/api/workshops", response_model=list[Workshop], tags=["Catálogo"])
    def workshops(request: Request, response: Response):
        open_session(request, response)
        return list(WORKSHOPS.values())

    @api.get("/api/payments", response_model=list[Payment], tags=["Pagamentos"])
    def history(request: Request):
        return [public_payment(row) for row in store.history(session(request))]

    @api.post("/api/payments", response_model=Payment, status_code=201, tags=["Pagamentos"])
    def create_payment(
        payload: PaymentInput, request: Request, response: Response,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
    ):
        owner = session(request)
        if key.version != 4:
            raise HTTPException(status_code=422, detail="Envie uma chave de idempotência UUID v4.")
        workshop = WORKSHOPS.get(payload.workshop_id)
        if workshop is None:
            raise HTTPException(status_code=422, detail="Selecione uma oficina disponível.")
        gw = request.app.state.gateway
        try:
            gw.ensure_configured()
        except GatewayError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        # Keep contact details out of the database. The digest detects changed
        # input on retries, and is scoped to this session.
        fingerprint = hashlib.sha256(json.dumps(
            [owner, workshop.id, payload.customer_name, payload.customer_email, gw.mode],
            ensure_ascii=False,
        ).encode()).hexdigest()
        row, new = store.reserve(owner, str(key), fingerprint, workshop, gw.mode)
        if not new:
            if row["fingerprint"] != fingerprint:
                raise HTTPException(status_code=409, detail="Esta chave já pertence a outro pedido.")
            response.status_code = 200
            return public_payment(row)

        try:
            result = gw.create_payment(
                row["id"], workshop.amount_cents, workshop.title, payload.customer_name, payload.customer_email,
            )
            row = apply_gateway_result(store, row, result)
        except GatewayError as error:
            status = "processing" if error.uncertain else "failed"
            row = store.update(
                row["id"], status, message=UNCERTAIN if error.uncertain else str(error), only_processing=True,
            )
        if row["status"] == "processing":
            response.status_code = 202
        return public_payment(row)

    @api.get("/api/payments/{reference}", response_model=Payment, tags=["Pagamentos"])
    def get_payment(reference: str, request: Request):
        return public_payment(find_owned(request, reference))

    @api.post("/api/payments/{reference}/refresh", response_model=Payment, tags=["Pagamentos"])
    def refresh(reference: str, request: Request):
        row = find_owned(request, reference)
        gw = request.app.state.gateway
        if gw.mode != row["mode"]:
            raise HTTPException(status_code=409, detail="O pedido pertence a outro modo de pagamento.")
        if gw.mode == "sandbox":
            row = sync(gw, row)
        return public_payment(row)

    @api.post("/api/payments/{reference}/simulate", response_model=Payment, tags=["Demonstração"])
    def simulate(reference: str, payload: Simulation, request: Request):
        row = find_owned(request, reference)
        if request.app.state.gateway.mode != "demo" or row["mode"] != "demo":
            raise HTTPException(status_code=403, detail="Simulação disponível apenas no modo demonstração.")
        row, changed = store.simulate(reference, payload.status)
        if not changed and row["status"] != payload.status:
            raise HTTPException(status_code=409, detail="A simulação deste pedido já foi concluída.")
        return public_payment(row)

    def apply_notification(gw, body: bytes, headers: Mapping[str, str]):
        try:
            reference, event_status = gw.verify_webhook(body, headers)
        except GatewayError as error:
            raise HTTPException(status_code=401, detail="Notificação inválida.") from error
        row = store.by_reference(reference)
        if row is None or row["mode"] != "sandbox":
            return
        digest = hashlib.sha256(body).hexdigest()
        try:
            lease = store.claim_webhook(digest, reference)
        except WebhookInProgress as error:
            raise HTTPException(status_code=503, detail="Notificação em processamento.", headers={"Retry-After": "3"}) from error
        if lease is None:
            return
        try:
            current = sync(gw, row)["status"]
            expected = "cancelled" if event_status == "canceled" else event_status
            if expected in STATUSES and current != expected and can_transition(current, expected):
                # O evento indica uma mudança que a consulta ainda não confirmou.
                raise HTTPException(status_code=503, detail="Aguardando confirmação do gateway.", headers={"Retry-After": "3"})
        except Exception:
            store.finish_webhook(digest, lease, completed=False)
            raise
        store.finish_webhook(digest, lease, completed=True)

    @api.post(WEBHOOK_PATH, response_class=PlainTextResponse, tags=["Gateway"])
    async def webhook(request: Request):
        gw = request.app.state.gateway
        if gw.mode != "sandbox":
            raise HTTPException(status_code=404, detail="Webhook disponível apenas em sandbox.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > WEBHOOK_LIMIT:
                raise HTTPException(status_code=413, detail="Notificação muito grande.")
            body.extend(chunk)
        await run_in_threadpool(apply_notification, gw, bytes(body), request.headers)
        return "success"

    api.mount("/static", StaticFiles(directory=STATIC), name="static")
    return api


app = create_app()
