"""Strict typed boundary between extraction and financial rules."""
import re
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, StrictBool, field_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


def key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def invoice_key(value: str) -> str:
    return "".join(key(value).split())


def money_minor(value: object) -> int:
    # Accept decimal strings only (JSON numbers are parsed into exact text).
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value.strip()):
        raise ValueError("Amount must be a positive decimal with at most two fractional digits.")
    amount = Decimal(value)
    if amount <= 0:
        raise ValueError("Amount must be greater than zero.")
    return int(amount * 100)


class InvoiceFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vendor: Text
    invoice_number: Text
    po_number: Text
    amount: str
    currency: Literal["INR", "USD"]

    @field_validator("amount")
    @classmethod
    def valid_amount(cls, value):
        money_minor(value)
        return value.strip()

    @field_validator("currency", mode="before")
    @classmethod
    def currency_code(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @property
    def cents(self):
        return money_minor(self.amount)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewer: Text
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    verified: StrictBool = False
