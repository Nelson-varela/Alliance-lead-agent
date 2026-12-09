"""Single place for configuration. Everything is overridable with LEADS_* env vars or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LEADS_", env_file=".env", extra="ignore")

    # --- paths -------------------------------------------------------------
    data_dir: Path = ROOT / "data"
    db_path: Path = ROOT / "leads.db"
    recordings_path: Path = ROOT / "tests" / "fixtures" / "llm_recordings.json"

    # --- LLM (any OpenAI-compatible endpoint; defaults point at Alibaba Qwen) --
    llm_mode: Literal["fake", "recorded", "live"] = "fake"
    llm_base_url: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen3.8-flash"
    llm_api_key: str = ""
    # Tried in order when the main model fails (quota 403, 429, timeout...). JSON list in the env var:
    # LEADS_LLM_FALLBACK_MODELS=["qwen4-35b-a3b","deepseek-v4.1-flash","kimi-k3"]
    llm_fallback_models: tuple[str, ...] = ()
    llm_network_retries: int = 2  # DNS / connection blips: retry the same model before moving on
    llm_quota_cooldown_s: float = 600.0  # a model that said 403/400/404 is skipped this long
    llm_transient_cooldown_s: float = 20.0  # a model that timed out / 429 / 5xx is skipped this long
    llm_timeout_s: float = 5.0
    # Qwen3 'thinking' models burn tokens and seconds on a task that needs neither: off by default.
    llm_disable_thinking: bool = True
    llm_record: bool = False  # live mode only: also append every response to recordings_path

    # --- policies ------------------------------------------------------------
    overflow_enabled: bool = True
    conversation_window_days: int = 7
    intake_stall_minutes: int = 30  # collecting this long without progress -> supervisor 'incomplete_lead'
    # Statuses that are NOT routed to the alliance owner (see DECISIONS D8).
    blocked_alliance_statuses: tuple[str, ...] = ("paused", "ended")

    # --- cost model. Sources checked 2026-12-06; prices change, re-check before quoting. -----------
    # LLM: qwen3.8-flash, Alibaba Model Studio, Singapore (International), USD per 1M tokens (official page,
    # "Last Updated: Dec 04, 2026"): input 0.15, output 0.47. Implicit cache reads 0.016 are ignored (conservative).
    llm_usd_per_1m_input: float = 0.15
    llm_usd_per_1m_output: float = 0.47
    # WhatsApp (Meta, per-message model since 2025-07-01). Meta bills ONLY delivered business -> user messages
    # (user messages are free). Replies inside the 24h customer-service window are "service" messages; since
    # 2026-10-01 each business number gets 1,000 free service messages per month and pays the rate after that
    # (the free tier is NOT netted out here: the report shows the marginal cost per message).
    # USD per delivered service message, rate card effective 2026-10-01. Meta publishes the per-country rates
    # only as downloadable rate cards (not readable when this was checked, 2026-12-06): these figures come from
    # third-party summaries that agree with each other. Confirm them against Meta's card before quoting.
    wa_usd_per_service_message: dict[str, float] = {"MX": 0.0085, "BR": 0.0068, "LATAM": 0.0113}
    # USD per MARKETING template (business-initiated outside the 24h window, e.g. a re-engagement reminder).
    # The slice sends none; used for the README estimate of the "reminder" next step.
    wa_usd_per_template: dict[str, float] = {"MX": 0.0397, "BR": 0.0625, "LATAM": 0.0740}
    # Extra fee your BSP adds per message (0 = Meta pass-through only). Ask the provider.
    bsp_usd_per_message: float = 0.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
