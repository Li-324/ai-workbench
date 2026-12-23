"""应用配置：全部通过环境变量 / .env 注入。"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 基础 ----
    app_name: str = "Insight Workbench"
    app_env: str = "development"
    app_version: str = "1.0.0"
    timezone: str = "Asia/Shanghai"
    secret_key: str = "dev-only-secret-change-me-0123456789abcdef"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 7
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # ---- 存储 ----
    database_url: str = "sqlite:///./data/app.db"
    data_dir: str = "./data"
    max_upload_mb: int = 10

    # ---- 初始账号 ----
    admin_username: str = "admin"
    admin_password: str = "Admin@12345"
    analyst_username: str = "analyst"
    analyst_password: str = "Analyst@12345"
    viewer_username: str = "viewer"
    viewer_password: str = "Viewer@12345"

    # ---- LLM ----
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_default_model: str = "deepseek-flash"
    llm_models: str = (
        '[{"id":"deepseek-flash","name":"DeepSeek V4.1 Flash","tag":"Fast","description":"响应快、成本低"},'
        '{"id":"deepseek-v4-pro","name":"DeepSeek V4 Pro","tag":"Pro","description":"推理更强"}]'
    )
    llm_timeout_seconds: float = 90.0
    llm_max_retries: int = 2
    chat_temperature: float = 0.6
    report_temperature: float = 0.2

    # ---- Embedding / RAG ----
    embedding_provider: str = "hash"  # hash | openai
    embedding_dim: int = 384
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    rag_top_k: int = 5
    rag_min_score: float = 0.05
    rag_chunk_chars: int = 480
    rag_chunk_overlap: int = 80

    # ---- 通知 ----
    notify_channels: str = "console"
    feishu_webhook_url: str = ""
    feishu_secret: str = ""
    wecom_webhook_url: str = ""

    # ---- 定时任务 / 监控 ----
    report_cron_hour: int = 9
    report_cron_minute: int = 15
    data_deadline_hour: int = 9
    data_deadline_minute: int = 0
    quality_interval_minutes: int = 30
    alert_cooldown_minutes: int = 360
    require_worker: bool = False
    worker_heartbeat_timeout_seconds: int = 120
    seed_history_days: int = 400
    grounding_max_unsupported_ratio: float = 0.2

    # ---- 派生属性 ----
    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).resolve()

    @property
    def models(self) -> list[dict]:
        try:
            data = json.loads(self.llm_models)
            if isinstance(data, list) and data:
                return data
        except (ValueError, TypeError):
            pass
        return [{"id": self.llm_default_model, "name": self.llm_default_model, "tag": "", "description": ""}]

    @property
    def model_ids(self) -> list[str]:
        return [m["id"] for m in self.models]

    @property
    def channels(self) -> list[str]:
        return [c.strip().lower() for c in self.notify_channels.split(",") if c.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in ("production", "prod")

    def subdir(self, name: str) -> Path:
        p = self.data_path / name
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()
