import base64
import hashlib
import hmac
import json
import os
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from dotenv import load_dotenv

from app.gateway import DemoGateway, GatewayError, PagsmileGateway, get_gateway


REFERENCE = "reserva-de-teste"
CHECKOUT = "http://checkout-testv2.pagsmile.com/?prepay_id=teste"


class PagsmileContractTests(unittest.TestCase):
    def gateway(self, handler):
        return PagsmileGateway(
            "app-ficticio", "chave-ficticia", "https://clube.example/api/webhooks/pagsmile",
            "assinatura-ficticia", transport=httpx.MockTransport(handler),
        )

    def created(self, url=CHECKOUT):
        return {"code": "10000", "trade_no": "provedor-01", "out_trade_no": REFERENCE, "web_url": url}

    def query_result(self, **overrides):
        return {
            "code": "10000", "trade_no": "provedor-01", "out_trade_no": REFERENCE,
            "trade_status": "SUCCESS", "order_amount": "12.30", "order_currency": "BRL", **overrides,
        }

    def create(self, gateway):
        return gateway.create_payment(REFERENCE, 1230, "Oficina de rua", "Visitante", "teste@example.org")

    def test_creation_uses_the_sandbox_protocol_and_normalizes_url_to_https(self):
        def handler(request):
            self.assertEqual(str(request.url), "https://gateway-test.pagsmile.com/trade/create")
            auth = base64.b64encode(b"app-ficticio:chave-ficticia").decode()
            self.assertEqual(request.headers["Authorization"], f"Basic {auth}")
            payload = json.loads(request.content)
            self.assertEqual(payload["out_trade_no"], REFERENCE)
            self.assertEqual(payload["order_amount"], "12.30")
            self.assertEqual(payload["order_currency"], "BRL")
            self.assertEqual(payload["trade_type"], "WEB")
            self.assertEqual(payload["method"], "PIX")
            self.assertEqual(payload["notify_url"], "https://clube.example/api/webhooks/pagsmile")
            self.assertEqual(payload["regions"], ["BRA"])
            self.assertEqual(payload["app_id"], "app-ficticio")
            self.assertEqual(payload["subject"], "Oficina de rua")
            self.assertEqual(payload["customer"]["email"], "teste@example.org")
            self.assertRegex(payload["timestamp"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$")
            return httpx.Response(200, json=self.created())

        result = self.create(self.gateway(handler))
        self.assertEqual(result.checkout_url, CHECKOUT.replace("http:", "https:"))
        self.assertEqual(result.provider_id, "provedor-01")
        self.assertEqual(result.status, "pending")

    def test_checkout_must_belong_to_sandbox(self):
        for url in [
            "https://checkout.pagsmile.com/", "https://example.org/", "https://example.org@checkout-test.pagsmile.com",
            "https://checkout-test.pagsmile.com:8443/", "javascript:alert(1)", None,
        ]:
            with self.subTest(url=url), self.assertRaises(GatewayError):
                self.create(self.gateway(lambda _: httpx.Response(200, json=self.created(url))))

    def test_query_returns_provider_reference_amount_and_status(self):
        def handler(request):
            self.assertEqual(str(request.url), "https://gateway-test.pagsmile.com/trade/query")
            self.assertEqual(json.loads(request.content)["out_trade_no"], REFERENCE)
            return httpx.Response(200, json=self.query_result())

        result = self.gateway(handler).get_payment(REFERENCE)
        self.assertEqual((result.status, result.currency, result.amount_cents), ("paid", "BRL", 1230))

    def test_query_requires_matching_identity_and_valid_money_and_status(self):
        for invalid in [
            {"out_trade_no": "outra-reserva"}, {"trade_no": ""}, {"trade_status": "NOVO"},
            {"order_amount": "Infinity"}, {"order_amount": "0.009"}, {"order_currency": "USD"},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(GatewayError):
                gateway = self.gateway(lambda _: httpx.Response(200, json=self.query_result(**invalid)))
                gateway.get_payment(REFERENCE)

    def test_ambiguous_failure_does_not_become_payment_refusal(self):
        def timeout(request):
            raise httpx.ReadTimeout("timeout", request=request)

        handlers = [
            timeout,
            lambda _: httpx.Response(503),
            lambda _: httpx.Response(200, text="resposta inválida"),
            lambda _: httpx.Response(200, json={"code": "40002", "sub_code": "duplicate-out_trade_no"}),
        ]
        for handler in handlers:
            with self.subTest(handler=handler), self.assertRaises(GatewayError) as caught:
                self.create(self.gateway(handler))
            self.assertTrue(caught.exception.uncertain)

    def test_failure_before_sending_does_not_leave_a_payment_in_processing(self):
        for error_type in [httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout]:
            def handler(request):
                raise error_type("indisponível", request=request)

            with self.subTest(error_type=error_type), self.assertRaises(GatewayError) as caught:
                self.create(self.gateway(handler))
            self.assertFalse(caught.exception.uncertain)

    def test_business_error_can_arrive_with_http_200(self):
        body = {"code": "40002", "sub_code": "invalid-signature", "sub_msg": "informação privada"}
        with self.assertRaises(GatewayError) as caught:
            self.create(self.gateway(lambda _: httpx.Response(200, json=body)))
        self.assertFalse(caught.exception.uncertain)
        self.assertNotIn("informação privada", str(caught.exception))

    def test_explicit_sandbox_never_falls_back_to_demo(self):
        with patch.dict(os.environ, {"PAYMENT_MODE": "sandbox"}, clear=True):
            gateway = get_gateway()
            self.assertEqual(gateway.mode, "sandbox")
            with self.assertRaises(GatewayError) as caught:
                self.create(gateway)
            self.assertFalse(caught.exception.uncertain)
        with patch.dict(os.environ, {"PAYMENT_MODE": "production"}, clear=True):
            with self.assertRaises(ValueError):
                get_gateway()
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsInstance(get_gateway(), DemoGateway)

    def test_webhook_signature_covers_original_body_and_app_identity(self):
        gateway = self.gateway(lambda _: self.fail("Validação da assinatura não faz consulta externa"))
        event = {"app_id": "app-ficticio", "out_trade_no": REFERENCE, "trade_status": "SUCCESS"}
        raw = json.dumps(event).encode()
        now = int(time.time())

        def headers(body, timestamp=now):
            signature = hmac.new(b"assinatura-ficticia", body, hashlib.sha256).hexdigest()
            return {"pagsmile-signature": f"t={timestamp},v2={signature}"}

        self.assertEqual(gateway.verify_webhook(raw, headers(raw)), (REFERENCE, "paid"))
        for reported, expected in [("PROCESSING", "pending"), ("FUTURE_STATUS", None), (None, None)]:
            with self.subTest(reported=reported):
                event_body = json.dumps({**event, "trade_status": reported}).encode()
                self.assertEqual(gateway.verify_webhook(event_body, headers(event_body)), (REFERENCE, expected))
        other_app = json.dumps({**event, "app_id": "outra-app"}).encode()
        for body, signature in [
            (raw + b" ", headers(raw)), (raw, headers(raw, now - 600)), (other_app, headers(other_app)),
            (b"[]", headers(b"[]")), (raw, {}),
        ]:
            with self.subTest(body=body, signature=signature), self.assertRaises(GatewayError):
                gateway.verify_webhook(body, signature)


@unittest.skipUnless(os.getenv("RUN_PAGSMILE_SANDBOX") == "1", "Sandbox remoto exige credenciais próprias")
class PagsmileLiveTests(unittest.TestCase):
    def test_create_and_query_the_same_sandbox_payment(self):
        load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
        gateway = get_gateway()
        self.assertEqual(gateway.mode, "sandbox", "Defina PAYMENT_MODE=sandbox para o teste remoto")
        reference = f"luz-smoke-{uuid.uuid4().hex}"
        created = gateway.create_payment(reference, 2900, "Teste de integração", "Visitante Teste", "teste@example.org")
        self.assertEqual(created.status, "pending")
        queried = gateway.get_payment(reference)
        self.assertEqual(queried.provider_id, created.provider_id)
        self.assertEqual((queried.amount_cents, queried.currency), (2900, "BRL"))
        self.assertEqual(queried.status, "pending")
