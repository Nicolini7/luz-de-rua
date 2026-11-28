from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from .models import Payment, Workshop


SESSION_LIFETIME = 30 * 24 * 60 * 60


class ProviderMismatch(ValueError):
    """A resposta identificou outra transação do provedor."""


class WebhookInProgress(Exception):
    """Outra requisição já está consultando esta notificação."""


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payments (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    request_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    workshop_id TEXT NOT NULL,
                    workshop_title TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                    mode TEXT NOT NULL CHECK (mode IN ('demo', 'sandbox')),
                    status TEXT NOT NULL CHECK (status IN (
                        'processing', 'pending', 'paid', 'failed', 'expired', 'cancelled', 'refunded'
                    )),
                    provider_id TEXT,
                    checkout_url TEXT,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (session_id, request_key)
                );
                CREATE INDEX IF NOT EXISTS payment_history ON payments (session_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS webhook_receipts (
                    digest TEXT PRIMARY KEY,
                    payment_id TEXT NOT NULL REFERENCES payments(id),
                    lease_until INTEGER
                );
            """)

    def session_id(self, token: str | None) -> str | None:
        if not token or len(token) != 43:
            return None
        digest = token_digest(token)
        with self.connection() as db:
            active = db.execute(
                "SELECT 1 FROM sessions WHERE id = ? AND expires_at > ?", (digest, int(time.time()))
            ).fetchone()
        return digest if active else None

    def open_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self.connection() as db:
            db.execute(
                "INSERT INTO sessions VALUES (?, ?)",
                (token_digest(token), int(time.time()) + SESSION_LIFETIME),
            )
        return token

    def reserve(self, session: str, key: str, fingerprint: str, workshop: Workshop, mode: str):
        reference = uuid4().hex
        now = timestamp()
        with self.connection() as db:
            inserted = db.execute(
                """INSERT INTO payments
                   (id, session_id, request_key, fingerprint, workshop_id, workshop_title,
                    amount_cents, mode, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'processing', ?, ?)
                   ON CONFLICT (session_id, request_key) DO NOTHING""",
                (reference, session, key, fingerprint, workshop.id, workshop.title,
                 workshop.amount_cents, mode, now, now),
            ).rowcount
            row = db.execute(
                "SELECT * FROM payments WHERE session_id = ? AND request_key = ?", (session, key)
            ).fetchone()
        return row, bool(inserted)

    def owned(self, session: str, reference: str):
        with self.connection() as db:
            return db.execute(
                "SELECT * FROM payments WHERE session_id = ? AND id = ?", (session, reference)
            ).fetchone()

    def by_reference(self, reference: str):
        with self.connection() as db:
            return db.execute("SELECT * FROM payments WHERE id = ?", (reference,)).fetchone()

    def history(self, session: str):
        with self.connection() as db:
            return db.execute(
                "SELECT * FROM payments WHERE session_id = ? ORDER BY created_at DESC, rowid DESC",
                (session,),
            ).fetchall()

    def claim_webhook(self, digest: str, reference: str) -> int | None:
        # NULL indica entrega concluída. A expiração permite retomar após uma queda.
        now = int(time.time())
        lease = now + 120
        with self.connection() as db:
            claimed = db.execute(
                """INSERT INTO webhook_receipts (digest, payment_id, lease_until) VALUES (?, ?, ?)
                   ON CONFLICT (digest) DO UPDATE SET lease_until = excluded.lease_until
                   WHERE webhook_receipts.lease_until <= ?""",
                (digest, reference, lease, now),
            ).rowcount
            if claimed:
                return lease
            row = db.execute("SELECT lease_until FROM webhook_receipts WHERE digest = ?", (digest,)).fetchone()
            if row["lease_until"] is not None:
                raise WebhookInProgress
            return None

    def finish_webhook(self, digest: str, lease: int, *, completed: bool):
        with self.connection() as db:
            db.execute(
                "UPDATE webhook_receipts SET lease_until = ? WHERE digest = ? AND lease_until = ?",
                (None if completed else int(time.time()) + 3, digest, lease),
            )

    def update(
        self, reference: str, status: str, *, provider_id=None, checkout_url=None,
        message=None, only_processing=False,
    ):
        # A webhook can finish before the checkout request returns. Compare and
        # commit under the same write lock, with no network call inside it.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM payments WHERE id = ?", (reference,)).fetchone()
            current = row["status"]
            if provider_id and row["provider_id"] and row["provider_id"] != provider_id:
                raise ProviderMismatch
            if only_processing and current != "processing":
                return row
            next_values = (status, provider_id or row["provider_id"], checkout_url or row["checkout_url"], message)
            current_values = (current, row["provider_id"], row["checkout_url"], row["message"])
            if next_values == current_values or (current != status and not can_transition(current, status)):
                return row
            db.execute(
                """UPDATE payments
                   SET status = ?, provider_id = ?, checkout_url = ?, message = ?, updated_at = ?
                   WHERE id = ?""",
                (*next_values, timestamp(), reference),
            )
            return db.execute("SELECT * FROM payments WHERE id = ?", (reference,)).fetchone()

    def simulate(self, reference: str, status: str):
        with self.connection() as db:
            changed = db.execute(
                """UPDATE payments SET status = ?, message = NULL, updated_at = ?
                   WHERE id = ? AND mode = 'demo' AND status = 'pending'""",
                (status, timestamp(), reference),
            ).rowcount
            row = db.execute("SELECT * FROM payments WHERE id = ?", (reference,)).fetchone()
        return row, bool(changed)


def can_transition(current: str, new: str) -> bool:
    if current == "processing":
        return True
    if current == "pending":
        return new != "processing"
    if current == "paid":
        return new == "refunded"
    return current != "refunded" and new in {"paid", "refunded"}


def public_payment(row: sqlite3.Row) -> Payment:
    values = dict(row)
    if values["status"] != "pending":
        values["checkout_url"] = None
    elif values["mode"] == "sandbox" and not values["checkout_url"]:
        values["message"] = (
            "A Pagsmile localizou o pedido, mas o link de checkout está indisponível. "
            "Atualize o status ou informe esta referência à equipe antes de iniciar outra compra."
        )
    return Payment.model_validate(values)
