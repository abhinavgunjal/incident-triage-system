"""Gemini token usage extraction and per-run USD cost estimation."""

from __future__ import annotations

from typing import Any

# Documented reference pricing (USD per 1,000,000 tokens): (input_rate, output_rate).
# Conservative public rates for Gemini Flash / Flash-Lite tiers.
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.1-flash-lite": (0.075, 0.30),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.0-flash-lite": (0.075, 0.30),
}
DEFAULT_PRICING_PER_1M: tuple[float, float] = (0.15, 0.60)


def extract_gemini_usage(response: Any) -> tuple[int, int, str | None]:
    """Safely extract (input_tokens, output_tokens, response_model) from a Gemini response."""
    usage = getattr(response, "usage_metadata", None)
    raw_in = getattr(usage, "prompt_token_count", 0) if usage is not None else 0
    raw_out = getattr(usage, "candidates_token_count", 0) if usage is not None else 0

    try:
        input_tokens = max(0, int(raw_in or 0))
    except (TypeError, ValueError):
        input_tokens = 0
    try:
        output_tokens = max(0, int(raw_out or 0))
    except (TypeError, ValueError):
        output_tokens = 0

    model_ver = getattr(response, "model_version", None)
    response_model = str(model_ver).strip() if isinstance(model_ver, str) and model_ver else None
    return input_tokens, output_tokens, response_model


def estimate_run_cost_usd(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Estimate USD cost for a run using documented per-1M model token rates."""
    normalized = (model or "").strip().lower()
    in_rate, out_rate = DEFAULT_PRICING_PER_1M
    for prefix, rates in MODEL_PRICING_USD_PER_1M.items():
        if normalized.startswith(prefix):
            in_rate, out_rate = rates
            break

    safe_in = max(0, int(input_tokens))
    safe_out = max(0, int(output_tokens))
    cost = (safe_in * in_rate + safe_out * out_rate) / 1_000_000.0
    return round(cost, 6)
