from concurrent.futures import ThreadPoolExecutor
import json
import time
from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.gateway import DemoGateway, GatewayError, GatewayResult, PagsmileGateway
from app.main import COOKIE, WEBHOOK_PATH, create_app


ORDER = {
    "workshop_id": "luz-natural",
    "customer_name": "Ana Silva",
    "customer_email": "ana@example.com",
}


class SandboxDouble:
    mode = "sandbox"
    name = "Pagsmile"

    def __init__(self):
        self.creations = 0
        self.queries = 0
        self.error = None
        self.next_query = GatewayResult("paid", provider_id="p1", amount_cents=8900, currency="BRL")

    def ensure_configured(self):
        pass

    def create_payment(self, reference, amount_cents, title, customer_name, customer_email):
        self.creations += 1
        if self.error:
            raise self.error
        return GatewayResult("pending", "https://checkout-test.pagsmile.com/pay/test", "p1")

    def get_payment(self, reference):
        self.queries += 1
        return self.next_query

    def verify_webhook(self, body, headers):
        if headers.get("pagsmile-signature") != "verified-by-adapter":
            raise GatewayError("Assinatura inválida.")
        event = json.loads(body)
        return event["out_trade_no"], event.get("trade_status")


def order(client, key=None, **fields):
    return client.post(
        "/api/payments", json=ORDER | fields, headers={"Idempotency-Key": str(key or uuid4())},
    )


def notify(client, reference, state="paid"):
    return client.post(
        WEBHOOK_PATH, json={"out_trade_no": reference, "trade_status": state},
        headers={"pagsmile-signature": "verified-by-adapter"},
    )


@pytest.fixture
def sandbox(tmp_path):
    gateway = SandboxDouble()
    with TestClient(create_app(tmp_path / "db.sqlite3", gateway)) as client:
        client.get("/api/config")
        yield client, gateway


def test_catalog_config_and_public_payment(tmp_path):
    database = tmp_path / "db.sqlite3"
    with TestClient(create_app(database, DemoGateway())) as client:
        res = client.get("/api/config")
        assert res.json() == {"mode": "demo", "gateway": "Simulador local"}
        assert "HttpOnly" in res.headers["set-cookie"]
        assert "samesite=lax" in res.headers["set-cookie"].lower()
        assert res.headers["cache-control"] == "no-store"
        offers = client.get("/api/workshops").json()
        assert [w["amount_cents"] for w in offers] == [8900, 11900, 9900]
        result = order(client)
        assert result.status_code == 201
        payment = result.json()
        assert payment["status"] == "pending"
        assert payment["amount_cents"] == 8900
        assert payment["currency"] == "BRL"
        assert not {"customer_name", "customer_email", "session_id", "request_key"} & payment.keys()
        token = client.cookies[COOKIE]
    # A new process can read the same anonymous history after restart.
    with TestClient(create_app(database, DemoGateway())) as next_client:
        next_client.cookies.set(COOKIE, token)
        assert next_client.get("/api/payments").json() == [payment]
        ref = payment["id"]
        assert next_client.get(f"/api/payments/{ref}").json() == payment
        assert next_client.get("/healthz").json() == {"status": "ok"}


@pytest.mark.parametrize("field,value", [
    ("workshop_id", "unknown"), ("amount_cents", 1), ("customer_email", "ana"),
    ("customer_name", " "), ("customer_name", "A"), ("customer_name", "Ana\nSilva"),
])
def test_reject_invalid_inputs_without_creating(sandbox, field, value):
    client, gw = sandbox
    r = order(client, **{field: value})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)
    assert gw.creations == 0
    assert client.get("/api/payments").json() == []


def test_request_key_and_origin_checks(sandbox):
    client, gw = sandbox
    assert client.post("/api/payments", json=ORDER).status_code == 422
    headers = {"Idempotency-Key": str(uuid4()), "Origin": "https://outro.example"}
    assert client.post("/api/payments", headers=headers, json=ORDER).status_code == 403
    assert gw.creations == 0


def test_session_required_and_history_isolation(sandbox):
    client, gw = sandbox
    ref = order(client).json()["id"]
    client.cookies.clear()
    assert order(client).status_code == 401
    client.get("/api/config")
    assert client.get("/api/payments").json() == []
    assert client.get(f"/api/payments/{ref}").status_code == 404
    assert client.post(f"/api/payments/{ref}/refresh").status_code == 404
    assert client.post(f"/api/payments/{ref}/simulate", json={"status": "paid"}).status_code == 404
    assert gw.creations == 1 and gw.queries == 0


def test_uncertain_creation_can_be_reconciled_without_duplication(sandbox):
    client, gw = sandbox
    gw.error = GatewayError("Tempo esgotado.", uncertain=True)
    key = uuid4()
    first = order(client, key)
    assert first.status_code == 202
    assert first.json()["status"] == "processing"
    ref = first.json()["id"]
    assert order(client, key).json()["id"] == ref
    assert order(client, key, workshop_id="composicao").status_code == 409
    confirmed = client.post(f"/api/payments/{ref}/refresh")
    assert confirmed.json()["status"] == "paid"
    assert confirmed.json()["message"] is None
    assert gw.creations == 1


def test_definitive_error_remains_visible_in_history(sandbox):
    client, gw = sandbox
    gw.error = GatewayError("Transação recusada.", uncertain=False)
    result = order(client).json()
    assert (result["status"], result["message"]) == ("failed", "Transação recusada.")
    assert client.get("/api/payments").json() == [result]


def test_query_after_lost_creation_response_explains_unavailable_checkout(sandbox):
    client, gw = sandbox
    gw.error = GatewayError("Resposta perdida.")
    ref = order(client).json()["id"]
    gw.next_query = GatewayResult("pending", provider_id="p1", amount_cents=8900, currency="BRL")
    payment = client.post(f"/api/payments/{ref}/refresh").json()
    assert payment["status"] == "pending"
    assert payment["checkout_url"] is None
    assert "link de checkout" in payment["message"]
    assert gw.creations == 1


def test_parallel_duplicate_and_callback_during_creation(tmp_path):
    entered, release = Event(), Event()

    class BlockingGateway(SandboxDouble):
        def create_payment(self, *args):
            result = super().create_payment(*args)
            entered.set()
            assert release.wait(10)
            return result

    gw = BlockingGateway()
    with TestClient(create_app(tmp_path / "db.sqlite3", gw)) as client:
        client.get("/api/config")
        key = uuid4()
        with ThreadPoolExecutor(1) as pool:
            in_flight = pool.submit(order, client, key)
            try:
                assert entered.wait(10)
                duplicate = order(client, key)
                assert duplicate.status_code == 200
                assert duplicate.json()["status"] == "processing"
                ref = duplicate.json()["id"]
                notification = notify(client, ref)
                assert notification.text == "success"
            finally:
                release.set()
            completed = in_flight.result().json()
            assert completed["id"] == ref and completed["status"] == "paid"
            assert completed["checkout_url"] is None
            assert gw.creations == 1


def test_authenticated_webhook_reconciles_and_handles_duplicates_and_refunds(sandbox):
    client, gw = sandbox
    ref = order(client).json()["id"]
    owner_cookie = client.cookies[COOKIE]
    client.cookies.clear()
    headers = {"pagsmile-signature": "verified-by-adapter"}
    assert client.post(WEBHOOK_PATH, content=ref).status_code == 401
    assert client.post(WEBHOOK_PATH, headers=headers, content=b"a" * 32769).status_code == 413
    assert gw.queries == 0
    for status in ["paid", "paid", "refunded", "pending"]:
        gw.next_query = GatewayResult(status, provider_id="p1", amount_cents=8900, currency="BRL")
        assert notify(client, ref, status).text == "success"
    assert gw.queries == 3
    client.cookies.set(COOKIE, owner_cookie)
    assert client.get(f"/api/payments/{ref}").json()["status"] == "refunded"


def test_concurrent_webhook_retry_and_persisted_receipt(tmp_path):
    started, release = Event(), Event()

    class SlowGateway(SandboxDouble):
        def get_payment(self, reference):
            result = super().get_payment(reference)
            started.set()
            assert release.wait(10)
            return result

    path = tmp_path / "db.sqlite3"
    gw = SlowGateway()
    with TestClient(create_app(path, gw)) as client:
        client.get("/api/config")
        ref = order(client).json()["id"]
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(notify, client, ref)
            try:
                assert started.wait(10)
                busy = notify(client, ref)
                assert busy.status_code == 503 and "retry-after" in busy.headers
            finally:
                release.set()
            assert first.result().text == "success"
    with TestClient(create_app(path, gw)) as restarted:
        assert notify(restarted, ref).text == "success"
    assert gw.queries == 1


def test_webhook_can_retry_after_gateway_lookup_fails(sandbox, monkeypatch):
    client, gw = sandbox
    now = int(time.time())
    monkeypatch.setattr("app.database.time.time", lambda: now)
    ref = order(client).json()["id"]
    gw.next_query = GatewayResult("paid", provider_id="p1", amount_cents=1, currency="BRL")
    assert notify(client, ref).status_code == 502
    gw.next_query = GatewayResult("paid", provider_id="p1", amount_cents=8900, currency="BRL")
    assert notify(client, ref).status_code == 503
    now += 3
    assert notify(client, ref).text == "success"
    assert gw.queries == 2


def test_webhook_waits_until_the_gateway_confirms_the_event(sandbox, monkeypatch):
    client, gw = sandbox
    now = int(time.time())
    monkeypatch.setattr("app.database.time.time", lambda: now)
    ref = order(client).json()["id"]
    gw.next_query = GatewayResult("pending", provider_id="p1", amount_cents=8900, currency="BRL")
    assert notify(client, ref, "paid").status_code == 503
    assert client.get(f"/api/payments/{ref}").json()["status"] == "pending"
    now += 3
    gw.next_query = GatewayResult("paid", provider_id="p1", amount_cents=8900, currency="BRL")
    assert notify(client, ref, "paid").text == "success"
    assert notify(client, ref, "paid").text == "success"
    assert gw.queries == 2


def test_all_html_uses_the_same_policy_and_docs_are_local(sandbox):
    client, _ = sandbox
    policy = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in policy and "base-uri 'none'" in policy
    for path in ["/static/index.html", "/docs", "/redoc", "/static/api-docs.html"]:
        doc = client.get(path)
        assert doc.status_code == 200 and doc.headers["content-security-policy"] == policy
    docs = client.get("/docs").text
    assert client.get("/redoc").text == docs
    assert "<script" not in docs and "https://" not in docs
    assert 'href="/openapi.json"' in docs
    assert client.get("/docs/oauth2-redirect").status_code == 404
    for path, operations in client.get("/openapi.json").json()["paths"].items():
        for method in operations:
            assert f"{method.upper()} {path}</dt>" in docs


@pytest.mark.parametrize("result", [
    GatewayResult("paid", provider_id="p1", amount_cents=1, currency="BRL"),
    GatewayResult("paid", provider_id="p1", amount_cents=8900, currency="USD"),
    GatewayResult("paid", provider_id="p1"),
    GatewayResult("paid", provider_id="other", amount_cents=8900, currency="BRL"),
])
def test_mismatched_gateway_result_leaves_order_pending(sandbox, result):
    client, gw = sandbox
    ref = order(client).json()["id"]
    gw.next_query = result
    assert client.post(f"/api/payments/{ref}/refresh").status_code == 502
    assert client.get(f"/api/payments/{ref}").json()["status"] == "pending"


def test_demo_endpoint_only_changes_demo_pending_payments(tmp_path):
    with TestClient(create_app(tmp_path / "demo.sqlite3", DemoGateway())) as client:
        client.get("/api/config")
        ref = order(client).json()["id"]
        url = f"/api/payments/{ref}/simulate"
        for _ in range(2):
            assert client.post(url, json={"status": "paid"}).json()["status"] == "paid"
        assert client.post(url, json={"status": "failed"}).status_code == 409
        assert client.post(f"/api/payments/{ref}/refresh").json()["status"] == "paid"
    with TestClient(create_app(tmp_path / "sandbox.sqlite3", SandboxDouble())) as client:
        client.get("/api/config")
        ref = order(client).json()["id"]
        assert client.post(f"/api/payments/{ref}/simulate", json={"status": "paid"}).status_code == 403
        assert client.get(f"/api/payments/{ref}").json()["status"] == "pending"


def test_missing_sandbox_credentials(tmp_path):
    gw = PagsmileGateway("", "", "")
    with TestClient(create_app(tmp_path / "db.sqlite3", gw)) as client:
        assert client.get("/api/config").json()["mode"] == "sandbox"
        r = order(client)
        assert r.status_code == 503 and "credenciais" in r.json()["detail"]
        assert client.get("/api/payments").json() == []
