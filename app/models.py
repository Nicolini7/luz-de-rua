from typing import Annotated, Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator


class Workshop(BaseModel):
    id: str
    title: str
    amount_cents: int


WORKSHOPS = {
    workshop.id: workshop
    for workshop in (
        Workshop(id="luz-natural", title="Luz natural na cidade", amount_cents=8900),
        Workshop(id="fotografia-de-rua", title="Fotografia de rua", amount_cents=11900),
        Workshop(id="composicao", title="Composição urbana", amount_cents=9900),
    )
}


class PaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workshop_id: str = Field(min_length=1, max_length=64)
    customer_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
    customer_email: EmailStr = Field(max_length=254)

    @field_validator("customer_name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        if any(unicodedata.category(character).startswith("C") for character in value):
            raise ValueError("Nome inválido.")
        return " ".join(value.split())


PaymentStatus = Literal["processing", "pending", "paid", "failed", "expired", "cancelled", "refunded"]


class Payment(BaseModel):
    id: str
    workshop_id: str
    workshop_title: str
    amount_cents: int
    currency: Literal["BRL"] = "BRL"
    mode: Literal["demo", "sandbox"]
    status: PaymentStatus
    checkout_url: str | None
    message: str | None
    created_at: str
    updated_at: str


class Simulation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["paid", "failed"]
