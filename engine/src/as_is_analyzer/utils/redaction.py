from __future__ import annotations

import re


SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|secret|token|access[_-]?token|refresh[_-]?token|api[_-]?key|client[_-]?secret)(\s*[:=]\s*)([^&,\s;]+)"
)
BEARER_TOKEN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SENSITIVE_FIELD = re.compile(
    r"(?i)(?:password|passwd|pwd|pin|secret|token|authorization|api[_-]?key|private[_-]?key|"
    r"credential|cookie|signature|hmac|propagation|account|acct|document|identification|"
    r"beneficiary|customer|(?:full|first|last|user|business|servicePoint)?name|email|phone|mobile|"
    r"clientData|evidenceData|monitor|description|comment|message|payload|metadata|query|callback|"
    r"clientIp|ipAddress|privateIp|latitude|longitude|geolocation|location|address|imei|imsi|"
    r"androidId|device|serial|macAddress|certificate|hash|fingerprint|uniqueCode|"
    r"identifier|(?:^|[_-])id(?:$|[_-])|id$|^id|number$|note|remark)"
)


def redact_sensitive_text(value: str) -> str:
    value = SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", value)
    value = BEARER_TOKEN.sub("Bearer [REDACTED]", value)
    value = JWT.sub("[REDACTED_JWT]", value)
    return EMAIL.sub("[REDACTED_EMAIL]", value)


def redact_structure(value):
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]" if SENSITIVE_FIELD.search(str(key)) else redact_structure(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_structure(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value