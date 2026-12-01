"""Application configuration via environment / .env file."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# repo root = backend/app/config.py -> up 3 levels
ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT / ".env", ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # T-Invest read-only token. Empty => offline/demo mode (no API calls).
    readonly_token: str = ""
    # Fernet key for token at-rest encryption (optional at dev).
    fernet_key: str = ""

    db_path: Path = ROOT / "data" / "invest.db"

    # Telegram bot (M4)
    bot_token: str = ""
    bot_chat_id: str = ""

    # sync schedule (MSK applied in scheduler)
    timezone: str = "Europe/Moscow"
    operations_interval_minutes: int = 60
    snapshot_hour_msk: int = 0
    snapshot_minute_msk: int = 10

    # tax settings — сверять ежегодно; прогрессивная шкала НДФЛ
    # [(upper_limit_rub or None, rate), ...] applied progressively
    tax_brackets: list[tuple[float | None, float]] = Field(
        default=[
            (2_400_000.0, 0.13),
            (5_000_000.0, 0.15),
            (20_000_000.0, 0.18),
            (50_000_000.0, 0.20),
            (None, 0.22),
        ]
    )
    ldv_years: int = 3
    loss_carryforward_years: int = 10

    # index strategy defaults
    index_coverage: float = 0.95          # target coverage of IMOEX weight
    # бумаги с весом в индексе ниже этого порога (%) оптимизатор не предлагает
    index_min_weight_pct: float = 0.5
    rebalance_drift_threshold: float = 0.20  # relative drift before selling
    # привилегированные (SBERP…) считаются вместе с обычными (SBER) при
    # подборе докупок к индексу
    optimizer_merge_preferred: bool = True
    # rebalance plan cost model
    broker_fee_bps: float = 0.05          # 0.05% commission
    spread_bps: float = 5.0               # assumed round-trip half-spread, bps

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    # тип вычета ИИС (А — взнос, Б — освобождение дохода); API брокера не
    # отдаёт, задаёт владелец — используется в лейблах и статусе ИИС
    iis_deduction_type: str = "A"

    # Some networks (corporate proxies) inject self-signed roots for ISS/T-Bank.
    # true: strict verify, with one automatic retry unverified (warns).
    ssl_verify: bool = True

    # ИИ-пост-оптимизация плана докупок (опционально): OpenAI-совместимый
    # эндпоинт (vLLM, api.lekhin.top…). Пустой ключ => режим выключен,
    # проект полностью работает без ИИ.
    ai_base_url: str = "https://api.lekhin.top/v1"
    ai_api_key: str = ""
    ai_model: str = "Qwen3.8-Flash-Next-AWQ-INT4"
    ai_timeout: float = 120.0

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    return s
