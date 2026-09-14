from __future__ import annotations

from datetime import date as Date
import json
import os
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


load_dotenv()

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash-lite")


class ProofParseError(RuntimeError):
    """Raised when Gemini returns output that cannot be parsed/validated."""


class ProofItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    stated_value: int | None = Field(default=None, ge=0)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return value.strip()


class Proof(BaseModel):
    """Structured version of a trading proof.

    Pydantic validates the shape and types after the LLM extracts the data.
    It does not decide whether a trade is good; it only keeps bad/malformed
    model output from silently entering your database.
    """

    model_config = ConfigDict(extra="forbid")

    giving: list[ProofItem] = Field(default_factory=list)
    receiving: list[ProofItem] = Field(default_factory=list)
    giving_total: int | None = Field(default=None, ge=0)
    receiving_total: int | None = Field(default=None, ge=0)
    overpay_amount: int | None = Field(default=None, ge=0)
    overpay_item: str | None = None
    sender: str | None = None
    receiver: str | None = None
    date: Date | None = None
    valid: bool

    # Filled by Python after parsing, not trusted from the LLM.
    calculated_overpay_amount: int | None = Field(default=None, ge=0)
    validation_warnings: list[str] = Field(default_factory=list)

    @field_validator("overpay_item", "sender", "receiver")
    @classmethod
    def clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


def _get_client():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing from your environment/.env file")

    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is not installed. Run: pip install google-genai"
        ) from exc

    return genai.Client(api_key=api_key)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
    if cleaned.lstrip().startswith("json\n"):
        cleaned = cleaned.lstrip()[5:]
    return cleaned.strip()


def _post_validate(proof: Proof) -> Proof:
    warnings = list(proof.validation_warnings)

    if not proof.valid:
        return proof.model_copy(
            update={"calculated_overpay_amount": None, "validation_warnings": warnings}
        )

    if not proof.giving or not proof.receiving:
        warnings.append("Valid proof is missing one or both trade sides")
        return proof.model_copy(
            update={
                "valid": False,
                "calculated_overpay_amount": None,
                "validation_warnings": warnings,
            }
        )

    # Prefer totals from the individual parsed items when every item has a value.
    giving_item_values = [item.stated_value for item in proof.giving]
    receiving_item_values = [item.stated_value for item in proof.receiving]

    calculated_giving_total: int | None = None
    calculated_receiving_total: int | None = None

    if giving_item_values and all(value is not None for value in giving_item_values):
        calculated_giving_total = sum(value for value in giving_item_values if value is not None)
    if receiving_item_values and all(value is not None for value in receiving_item_values):
        calculated_receiving_total = sum(
            value for value in receiving_item_values if value is not None
        )

    giving_total = (
        calculated_giving_total
        if calculated_giving_total is not None
        else proof.giving_total
    )
    receiving_total = (
        calculated_receiving_total
        if calculated_receiving_total is not None
        else proof.receiving_total
    )

    if calculated_giving_total is not None and proof.giving_total not in (None, calculated_giving_total):
        warnings.append(
            f"LLM giving_total={proof.giving_total} but item values sum to {calculated_giving_total}"
        )
    if calculated_receiving_total is not None and proof.receiving_total not in (
        None,
        calculated_receiving_total,
    ):
        warnings.append(
            f"LLM receiving_total={proof.receiving_total} but item values sum to {calculated_receiving_total}"
        )

    calculated_overpay: int | None = None
    if giving_total is not None and receiving_total is not None:
        calculated_overpay = abs(receiving_total - giving_total)
        if proof.overpay_amount not in (None, calculated_overpay):
            warnings.append(
                f"LLM overpay_amount={proof.overpay_amount} but Python calculates {calculated_overpay}"
            )

    return proof.model_copy(
        update={
            "giving_total": giving_total,
            "receiving_total": receiving_total,
            "calculated_overpay_amount": calculated_overpay,
            "validation_warnings": warnings,
        }
    )


def parse_proof(raw_message: str) -> Proof:
    if not raw_message or not raw_message.strip():
        return Proof(valid=False)

    prompt = f"""
Parse this Roblox trading proof into JSON. Extract information only; do not judge
whether the trade is good or bad.

Proof:
{raw_message}

Return ONLY a single JSON object with exactly these keys:
{{
  "giving": [{{"name": "Item A", "stated_value": 13100}}],
  "receiving": [{{"name": "Item B", "stated_value": 19400}}],
  "giving_total": 13100,
  "receiving_total": 19400,
  "overpay_amount": 6300,
  "overpay_item": "Item A",
  "sender": "username or null",
  "receiver": "username or null",
  "date": "YYYY-MM-DD or null",
  "valid": true
}}

Rules:
- No markdown and no backticks.
- Monetary/value fields are integer Robux amounts. Convert 6.3k -> 6300.
- Keep each side of the trade separate.
- If a total is not explicitly stated but all item values are stated, calculate it.
- If an individual item's value is unknown, use null for stated_value.
- overpay_item is the item the proof text says the OP is "on"; use null if unclear.
- If the message is empty, spam, unrelated, or too ambiguous to parse, set valid=false.
""".strip()

    client = _get_client()
    response = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)

    try:
        payload: dict[str, Any] = json.loads(_strip_code_fences(response.text))
        # These fields are Python-owned. Ignore them if a model ever emits them.
        payload.pop("calculated_overpay_amount", None)
        payload.pop("validation_warnings", None)
        proof = Proof.model_validate(payload)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise ProofParseError(f"Gemini returned invalid proof data: {exc}") from exc

    return _post_validate(proof)
