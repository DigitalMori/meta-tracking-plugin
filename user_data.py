"""Customer information parameters of the Conversions API, normalized and SHA-256 hashed as Meta requires.

Only hashes of personal data leave the shop; browser identifiers (_fbp/_fbc), IP and user agent are sent
as they are, as the API expects.
"""

import hashlib
import re
import unicodedata
from typing import Any, Dict, Optional

_NOT_LETTERS = re.compile(r"[\W\d_]+", re.UNICODE)
_NOT_ALNUM = re.compile(r"[^0-9a-z]+")


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_email(value: Optional[str]) -> str:
    text = str(value or "").strip().lower()
    return text if "@" in text else ""


def normalize_phone(value: Optional[str]) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if str(value or "").strip().startswith("00"):
        digits = digits[2:]
    return digits if len(digits) >= 6 else ""


def normalize_name(value: Optional[str]) -> str:
    text = unicodedata.normalize("NFC", str(value or "").strip().lower())
    return _NOT_LETTERS.sub("", text)


def normalize_city(value: Optional[str]) -> str:
    return normalize_name(value)


def normalize_postal_code(value: Optional[str]) -> str:
    return _NOT_ALNUM.sub("", str(value or "").strip().lower())


def _split_name(full_name: Optional[str]) -> tuple:
    parts = str(full_name or "").strip().split()
    if len(parts) < 2:
        return (parts[0] if parts else ""), ""
    return parts[0], parts[-1]


def build_user_data(order: Any, visitor: Any = None) -> Dict[str, Any]:
    """``user_data`` of a server event for ``order`` (OrderDetailPublic) and its consenting ``visitor`` row."""
    first = getattr(order, "customer_first_name", None)
    last = getattr(order, "customer_last_name", None)
    if not first and not last:
        first, last = _split_name(getattr(order, "shipping_name", None))

    plain = {
        "em": normalize_email(getattr(order, "customer_email", None) or getattr(order, "shipping_email", None)),
        "ph": normalize_phone(getattr(order, "shipping_phone", None)),
        "fn": normalize_name(first),
        "ln": normalize_name(last),
        "ct": normalize_city(getattr(order, "shipping_city", None)),
        "zp": normalize_postal_code(getattr(order, "shipping_postal_code", None)),
    }
    data: Dict[str, Any] = {key: [sha256(value)] for key, value in plain.items() if value}
    user_id = getattr(order, "user_id", None)
    if user_id:
        data["external_id"] = [sha256(str(user_id))]
    if visitor is not None:
        for key, attr in (("fbp", "fbp"), ("fbc", "fbc"), ("client_ip_address", "client_ip"), ("client_user_agent", "user_agent")):
            value = getattr(visitor, attr, None)
            if value:
                data[key] = value
    return data
