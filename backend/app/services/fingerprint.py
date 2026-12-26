"""Deterministic log fingerprinting for alert-storm deduplication."""

from __future__ import annotations

import hashlib
import re

from backend.app.models.incident import LogEventIn

# Ordered from most specific to least specific so structured tokens like ISO timestamps
# and UUIDs are masked before generic numeric IDs.
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_SLASH_TS_RE = re.compile(r"\b\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\b")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_PREFIXED_HEX_ID_RE = re.compile(r"\b(?:tr|req|span|cor)-[0-9a-fA-F]{6,}\b")
_MEMORY_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
_IPV6_RE = re.compile(r"\[?(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\]?(?::\d{1,5})?")
_NUMERIC_TOKEN_RE = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?(?=(?:ms|s|us|ns|%|\b))")
_WHITESPACE_RE = re.compile(r"\s+")
_PYTHON_FRAME_RE = re.compile(r'^File\s+"[^"]+",\s+line\s+\d+.*')


def extract_top_stack_frame(stack_trace: str | None) -> str:
    """Return the innermost stack frame (or first non-empty line) for fingerprinting."""
    if not stack_trace or not stack_trace.strip():
        return ""
    lines = [line.strip() for line in stack_trace.splitlines() if line.strip()]
    if not lines:
        return ""
    py_frames = [line for line in lines if _PYTHON_FRAME_RE.match(line)]
    if py_frames:
        return py_frames[-1]
    return lines[0]


def normalize_dynamic_tokens(text: str | None) -> str:
    """Replace dynamic runtime tokens with canonical placeholders."""
    if not text:
        return ""
    cleaned = _ISO_TS_RE.sub("<TS>", text)
    cleaned = _SLASH_TS_RE.sub("<TS>", cleaned)
    cleaned = _UUID_RE.sub("<UUID>", cleaned)
    cleaned = _PREFIXED_HEX_ID_RE.sub("<ID>", cleaned)
    cleaned = _MEMORY_ADDR_RE.sub("<ADDR>", cleaned)
    cleaned = _IPV4_RE.sub("<IP>", cleaned)
    cleaned = _IPV6_RE.sub("<IP>", cleaned)
    cleaned = _NUMERIC_TOKEN_RE.sub("<NUM>", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip().lower()
    return cleaned


def compute_fingerprint(
    *,
    service: str,
    environment: str,
    error_type: str | None,
    message: str,
    stack_trace: str | None,
) -> str:
    """Compute a deterministic SHA-256 fingerprint from normalized failure fields."""
    norm_service = service.strip().lower()
    norm_env = environment.strip().lower()
    norm_error = normalize_dynamic_tokens(error_type or "")
    norm_message = normalize_dynamic_tokens(message)
    norm_frame = normalize_dynamic_tokens(extract_top_stack_frame(stack_trace))
    canonical = "|".join((norm_service, norm_env, norm_error, norm_message, norm_frame))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_incident_title(log: LogEventIn) -> str:
    """Build a concise human-readable incident title from the representative log event."""
    head = log.error_type or log.level
    summary = _WHITESPACE_RE.sub(" ", log.message).strip()
    title = f"[{log.service}] {head}: {summary}"
    if len(title) <= 160:
        return title
    return title[:157] + "..."
