"""Pure, deterministic business rules. The LLM cannot authorize ledger writes."""
from dataclasses import dataclass, field

from pydantic import ValidationError

from .models import InvoiceFields, key


@dataclass
class Decision:
    hard: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)

    @property
    def auto_post(self):
        return not self.hard and not self.review


def decide(fields: dict, method: str, issue: str, po: dict | None, spent: int, duplicate: bool):
    result = Decision()
    if issue:
        result.hard.append("EXTRACTION_UNRESOLVED")
    if method == "gemini":
        result.review.append("VERIFY_AI_FIELDS")
    elif method not in {"json", "template_txt", "template_pdf"}:
        result.hard.append("NO_VERIFIED_EXTRACTION")
    if duplicate:
        result.hard.append("DUPLICATE_INVOICE")
    try:
        invoice = InvoiceFields.model_validate(fields)
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            field_name = str(error["loc"][0]) if error["loc"] else ""
            reason = {"amount": "INVALID_AMOUNT", "currency": "INVALID_CURRENCY",
                      "po_number": "MISSING_OR_INVALID_PO"}.get(field_name, "INVALID_FIELDS")
            if reason not in result.hard:
                result.hard.append(reason)
        return result
    if po is None:
        result.hard.append("MISSING_PO")
        return result
    if key(invoice.vendor) != key(po["vendor"]):
        result.hard.append("VENDOR_MISMATCH")
    if invoice.currency != po["currency"]:
        result.hard.append("CURRENCY_MISMATCH")
    else:
        if invoice.cents > po["budget_minor"] - spent:
            result.hard.append("SPENDING_LIMIT")
        if invoice.cents > po["auto_limit_minor"]:
            result.review.append("HIGH_VALUE")
    return result
