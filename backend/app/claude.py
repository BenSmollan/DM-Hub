"""Shared bits for calling Claude.

Heavy-model calls (adventure reading, map checks, recaps) go through `heavy()`: on the Claude API it uses the
beta Messages endpoint with server-side refusal fallback ("default" routing), so a request a safety classifier
declines (dark fantasy text can occasionally trip one) is re-run on a fallback model inside the same call
instead of coming back empty. Test doubles without a `beta` attribute get the plain endpoint.
"""
from __future__ import annotations

FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}


def heavy(client, model: str):
    """(messages endpoint, extra kwargs) for a heavy-model request."""
    beta = getattr(client, "beta", None)
    if beta is not None and model in FALLBACK_MODELS:
        return beta.messages, {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    return client.messages, {}
