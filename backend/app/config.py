"""Static configuration (from .env) and runtime-editable settings defaults.

Secrets and machine-level config come from environment variables / `.env`.
Everything the DM can change from the Settings tab lives in the `settings`
table and falls back to RUNTIME_DEFAULTS.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]  # repo root (dm-copilot/)
load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass
class Env:
    data_dir: Path = field(default_factory=lambda: Path(_env("DMC_DATA_DIR", str(ROOT / "data"))).resolve())
    host: str = field(default_factory=lambda: _env("DMC_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("DMC_PORT", "8000")))
    phone_port: int = field(default_factory=lambda: int(_env("DMC_PHONE_PORT", "8443")))
    phone_enabled: bool = field(default_factory=lambda: _env("DMC_PHONE_MIC", "1") == "1")
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    deepgram_api_key: str = field(default_factory=lambda: _env("DEEPGRAM_API_KEY"))
    deepgram_url: str = field(default_factory=lambda: _env("DEEPGRAM_URL", "wss://api.deepgram.com/v1/listen"))
    voice_id: bool = field(default_factory=lambda: _env("DMC_VOICE_ID", "1") == "1")
    dev_mode: bool = field(default_factory=lambda: _env("DMC_DEV", "1") == "1")

    @property
    def db_url(self) -> str:
        return _env("DMC_DB_URL", f"sqlite:///{self.data_dir / 'dmcopilot.db'}")

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def cert_dir(self) -> Path:
        return self.data_dir / "certs"


env = Env()


# Runtime settings the DM can edit in the UI. Values are JSON-serialisable.
RUNTIME_DEFAULTS: dict = {
    # Speech-to-text
    "stt_provider": "auto",              # auto | deepgram | whisper | mock
    "stt_model": "nova-3",
    "stt_language": "en",
    "whisper_model": "small.en",
    "whisper_device": "auto",            # auto | cpu | cuda
    # Audio gating / cost control
    "silence_threshold": 0.012,          # RMS (0..1) below which a chunk counts as silence
    "speech_hangover_s": 0.8,            # keep sending this long after speech stops
    "idle_close_s": 20,                  # close the STT stream after this much silence
    "max_backlog_s": 600,                # audio buffered while STT is unreachable
    "keep_audio": False,                 # store raw session audio on disk
    # LLM
    "llm_live_model": "claude-haiku-5-5",
    "llm_heavy_model": "claude-opus-5-5",
    # Cost (USD). Rates are editable because providers change pricing.
    "spend_cap_usd": 10.0,
    "stt_rate_per_min": 0.0077,
    "llm_prices": {  # per million tokens: [input, output, cache_read, cache_write]
        "claude-haiku-5-5": [0.10, 0.50, 0.01, 0.125],
        "claude-sonnet-5-5": [2.00, 10.00, 0.10, 2.50],
        "claude-opus-5-5": [4.00, 20.00, 0.20, 5.00],
    },
    # Voice identification
    "voice_match_threshold": 0.38,       # tuned on a simulated table (laptop mic, room echo, 0.5–2.5 m away)
    # Listener (Phase 2)
    "listener_mode": "auto",             # auto (Claude if a key is set, else offline rules) | rules | off
    "auto_apply_confidence": 0.85,       # at or above: apply automatically with Undo; below: "Apply?" card
    "listener_debounce_s": 0.8,
    # Optional nudges (Phase 6)
    "spotlight_nudges": False,           # spotlight + break reminders (off by default)
    "quiet_minutes": 20,
    "break_every_minutes": 90,
    "phone_host": "",                    # address phones use to reach this computer ("" = pick automatically)
}
