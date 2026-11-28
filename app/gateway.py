"""Cliente servidor a servidor do checkout hospedado da Pagsmile (sandbox)."""

import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, urlunsplit

import httpx


SANDBOX_API = "https://gateway-test.pagsmile.com"
CHECKOUT_HOSTS = {"checkout-test.pagsmile.com", "checkout-testv2.pagsmile.com"}
PIX_STATUSES = {
    "INITIAL": "pending",
    "PROCESSING": "pending",
    "REFUSE_FAILED": "pending",
    "SUCCESS": "paid",
    "REFUSED": "failed",
    "EXPIRED": "expired",
    "CANCEL": "canceled",
    "REFUNDED": "refunded",
}
INVALID_RESPONSE = "A Pagsmile devolveu dados inesperados. Consulte o pagamento novamente."


@dataclass(frozen=True)
class GatewayResult:
    status: str
    checkout_url: str | None = None
    provider_id: str | None = None
    amount_cents: int | None = None
    currency: str | None = None


class GatewayError(Exception):
    """A mensagem é pública. uncertain sinaliza que a cobrança pode já existir."""

    def __init__(self, message: str, *, uncertain: bool = True):
        super().__init__(message)
        self.uncertain = uncertain


def _checkout_url(raw: object) -> str:
    if not isinstance(raw, str) or "\\" in raw or any(c.isspace() for c in raw):
        raise GatewayError(INVALID_RESPONSE)
    try:
        url = urlsplit(raw)
        valid = (
            url.scheme in {"http", "https"}
            and url.netloc.lower() in CHECKOUT_HOSTS
            and url.hostname in CHECKOUT_HOSTS
        )
    except ValueError:
        valid = False
    if not valid:
        raise GatewayError(INVALID_RESPONSE)
    # O exemplo do provedor usa http. O navegador sempre abre o checkout via TLS.
    return urlunsplit(url._replace(scheme="https"))


def _amount_cents(raw: object) -> int:
    try:
        amount = Decimal(str(raw))
        if amount.is_finite() and 0 < amount <= 999_999_999:
            cents = amount * 100
            if cents == cents.to_integral_value():
                return int(cents)
    except InvalidOperation:
        pass
    raise GatewayError(INVALID_RESPONSE)


class PagsmileGateway:
    mode = "sandbox"
    name = "Pagsmile"

    def __init__(
        self, app_id: str, security_key: str, notify_url: str,
        webhook_secret: str = "", *, transport: httpx.BaseTransport | None = None,
    ):
        self.app_id = app_id
        self._security_key = security_key
        self._webhook_secret = webhook_secret or security_key
        self.notify_url = notify_url
        self._transport = transport

    def ensure_configured(self) -> None:
        if not self.app_id or not self._security_key:
            raise GatewayError("Configure as credenciais de sandbox da Pagsmile.", uncertain=False)
        try:
            url = urlsplit(self.notify_url)
            valid = url.scheme == "https" and bool(url.hostname) and not url.username
        except ValueError:
            valid = False
        if not valid:
            raise GatewayError("Configure uma URL HTTPS para o webhook da Pagsmile.", uncertain=False)

    def _request(self, path: str, reference: str, **fields) -> dict:
        self.ensure_configured()
        payload = {
            "app_id": self.app_id,
            "out_trade_no": reference,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            **fields,
        }
        try:
            with httpx.Client(
                base_url=SANDBOX_API, auth=(self.app_id, self._security_key),
                timeout=10.0, follow_redirects=False, transport=self._transport,
            ) as client:
                response = client.post(path, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            # Nenhuma conexão foi obtida para transmitir a requisição.
            raise GatewayError(
                "Não foi possível conectar à Pagsmile. Tente novamente em instantes.", uncertain=False
            ) from None
        except httpx.RequestError:
            raise GatewayError("Sem resposta da Pagsmile. Tente consultar novamente.") from None
        if response.status_code in (401, 403):
            raise GatewayError("A Pagsmile recusou as credenciais de sandbox.", uncertain=False)
        if not response.is_success:
            raise GatewayError("A Pagsmile está indisponível. Tente consultar novamente.")
        try:
            data = response.json()
        except ValueError:
            raise GatewayError(INVALID_RESPONSE) from None
        if not isinstance(data, dict):
            raise GatewayError(INVALID_RESPONSE)
        # A Pagsmile também retorna HTTP 200 quando a operação falha.
        if data.get("code") != "10000":
            code = str(data.get("code", ""))
            sub_code = str(data.get("sub_code", ""))
            duplicate = sub_code in {"duplicate-out_trade_no", "dublicate-order", "dublicate-data"}
            known_errors = {
                "20000", "30000", "30001", "30003", "30004", "40001", "40002",
                "40004", "40005", "70001", "90001",
            }
            if duplicate or code not in known_errors:
                raise GatewayError("Consulte a referência para confirmar o resultado na Pagsmile.")
            if code == "30000" or sub_code in {"invalid-signature", "appid-mismatch"}:
                raise GatewayError("Confira as credenciais de sandbox da Pagsmile.", uncertain=False)
            raise GatewayError("A Pagsmile recusou a solicitação.", uncertain=False)
        if data.get("out_trade_no") != reference or not isinstance(data.get("trade_no"), str) or not data["trade_no"]:
            raise GatewayError(INVALID_RESPONSE)
        return data

    def create_payment(
        self, reference: str, amount_cents: int, title: str,
        customer_name: str, customer_email: str,
    ) -> GatewayResult:
        data = self._request(
            "/trade/create", reference, trade_type="WEB", method="PIX", regions=["BRA"],
            order_amount=f"{amount_cents // 100}.{amount_cents % 100:02d}",
            order_currency="BRL", subject=title, content=title, notify_url=self.notify_url,
            buyer_id=hashlib.sha256(customer_email.casefold().encode()).hexdigest(),
            customer={"name": customer_name, "email": customer_email},
        )
        return GatewayResult("pending", _checkout_url(data.get("web_url")), data["trade_no"])

    def get_payment(self, reference: str) -> GatewayResult:
        data = self._request("/trade/query", reference)
        status = data.get("trade_status")
        if not isinstance(status, str) or status not in PIX_STATUSES or data.get("order_currency") != "BRL":
            raise GatewayError(INVALID_RESPONSE)
        return GatewayResult(
            status=PIX_STATUSES[status], provider_id=data["trade_no"],
            amount_cents=_amount_cents(data.get("order_amount")), currency="BRL",
        )

    def verify_webhook(self, body: bytes, headers: Mapping[str, str]) -> tuple[str, str | None]:
        """Retorna referência e status esperado. A confirmação vem da consulta autenticada."""
        invalid = GatewayError("Notificação da Pagsmile inválida.", uncertain=False)
        signature = httpx.Headers(headers).get("Pagsmile-Signature", "")
        fields = {}
        for item in signature.split(","):
            key, sep, value = item.strip().partition("=")
            if sep and key in {"t", "v2"}:
                if key in fields:
                    raise invalid
                fields[key] = value
        timestamp = fields.get("t", "")
        digest = fields.get("v2", "")
        if (
            not self.app_id or not self._webhook_secret or len(body) > 32_768
            or not re.fullmatch(r"[0-9]{1,11}", timestamp)
            or abs(time.time() - int(timestamp)) > 300
            or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        ):
            raise invalid
        expected = hmac.new(self._webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(digest.lower(), expected):
            raise invalid
        try:
            event = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            raise invalid from None
        if not isinstance(event, dict) or event.get("app_id") != self.app_id:
            raise invalid
        reference = event.get("out_trade_no")
        if not isinstance(reference, str) or not 1 <= len(reference) <= 64:
            raise invalid
        reported = event.get("trade_status")
        expected_status = PIX_STATUSES.get(reported) if isinstance(reported, str) else None
        return reference, expected_status


class DemoGateway:
    mode = "demo"
    name = "Simulador local"

    def ensure_configured(self) -> None:
        pass

    def create_payment(
        self, reference: str, amount_cents: int, title: str,
        customer_name: str, customer_email: str,
    ) -> GatewayResult:
        return GatewayResult("pending", provider_id=f"demo-{reference}", amount_cents=amount_cents, currency="BRL")

    def get_payment(self, reference: str) -> GatewayResult:
        raise GatewayError("O histórico da demonstração está disponível no banco local.", uncertain=False)

    def verify_webhook(self, body: bytes, headers: Mapping[str, str]) -> tuple[str, str | None]:
        raise GatewayError("Webhooks estão disponíveis no modo sandbox.", uncertain=False)


def get_gateway() -> PagsmileGateway | DemoGateway:
    mode = os.getenv("PAYMENT_MODE", "demo").strip().lower()
    if mode == "demo":
        return DemoGateway()
    if mode != "sandbox":
        raise ValueError("PAYMENT_MODE deve ser demo ou sandbox.")
    return PagsmileGateway(
        os.getenv("PAGSMILE_APP_ID", "").strip(), os.getenv("PAGSMILE_SECURITY_KEY", "").strip(),
        os.getenv("PAGSMILE_NOTIFY_URL", "").strip(), os.getenv("PAGSMILE_WEBHOOK_SECRET", "").strip(),
    )
