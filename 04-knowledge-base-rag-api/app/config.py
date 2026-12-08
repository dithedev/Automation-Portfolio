"""Load and validate application settings from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from app.constants import (
    ANALYSIS_MAX_OUTPUT_TOKENS,
    ANSWER_MAX_OUTPUT_TOKENS,
    APP_HOST_DEFAULT,
    APP_PORT_DEFAULT,
    ASK_BODY_MAX_BYTES,
    ASK_MAX_ACTIVE,
    ASK_QUEUE_SIZE,
    ASK_QUEUE_TIMEOUT_SECONDS,
    ASSESSMENT_MAX_OUTPUT_TOKENS,
    ASSESSMENT_TOKEN_BUDGET,
    DEFAULT_ACTIVE_ALIAS,
    DEFAULT_COLLECTION_PREFIX,
    DEFAULT_CORPUS_NAME,
    DEMO_SPEND_CAP_USD,
    DIRECT_GROUNDED_MAX_OUTPUT_TOKENS,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL_NAME,
    EVIDENCE_TOKEN_BUDGET,
    INDEX_RETENTION_PREVIOUS,
    MAX_QUERY_PARTS,
    MEMORY_TOKEN_BUDGET,
    MONTHLY_SPEND_CAP_USD,
    OPENAI_MODEL_NAME,
    OPENAI_QUALITY_MODEL_SOL,
    QUERY_EMBEDDING_LRU_SIZE,
    QUERY_EMBEDDING_TTL_SECONDS,
    REPAIR_MAX_OUTPUT_TOKENS,
    REQUEST_DEADLINE_SECONDS,
    RETRIEVAL_DENSE_PREFETCH,
    RETRIEVAL_FUSED_LIMIT,
    RETRIEVAL_SPARSE_PREFETCH,
    SUMMARY_MAX_OUTPUT_TOKENS,
    SUMMARY_REBUILD_AFTER_VERSIONS,
    SUMMARY_TRIGGER_TOKENS,
    SUMMARY_TRIGGER_TURNS,
    VERIFIER_MAX_OUTPUT_TOKENS,
)
from app.texts.config import (
    ERROR_DEBUG_TRACE_DIR_PUBLIC,
    ERROR_OPENAI_API_KEY_REQUIRED,
    ERROR_RETRIEVAL_FUSED_LIMIT,
)


class Settings(BaseSettings):
    """Store validated settings required by the application and its adapters."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    postgres_host: str = Field(default="127.0.0.1", min_length=1)
    postgres_port: int = Field(default=5433, ge=1, le=65535)
    postgres_db: str = Field(min_length=1)
    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr
    database_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)

    database_schema: str = Field(default="rag", pattern=r"^[a-z][a-z0-9_]{0,47}$")
    database_pool_size: int = Field(default=5, ge=1, le=20)
    database_max_overflow: int = Field(default=0, ge=0, le=20)
    database_pool_timeout_seconds: int = Field(default=5, ge=1, le=60)
    database_statement_timeout_ms: int = Field(default=10000, ge=100, le=120000)
    database_lock_timeout_ms: int = Field(default=2000, ge=100, le=30000)
    database_idle_transaction_timeout_ms: int = Field(default=30000, ge=1000, le=120000)
    postgres_sslmode: Literal["disable", "require", "verify-ca", "verify-full"] = "disable"
    postgres_sslrootcert: str | None = None
    migration_postgres_host: str | None = None
    migration_postgres_port: int | None = Field(default=None, ge=1, le=65535)
    migration_postgres_db: str | None = None
    migration_postgres_user: str | None = None
    migration_postgres_password: SecretStr | None = None

    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:6333")
    qdrant_timeout_seconds: int = Field(default=5, ge=1, le=60)
    qdrant_api_key: SecretStr | None = None
    qdrant_active_alias: str = Field(default=DEFAULT_ACTIVE_ALIAS, min_length=1)
    qdrant_collection_prefix: str = Field(
        default=DEFAULT_COLLECTION_PREFIX,
        pattern=r"^[a-z][a-z0-9_]{0,31}$",
    )
    qdrant_upsert_batch_size: int = Field(default=128, ge=1, le=1024)

    app_env: Literal["local", "demo", "cloud"] = "local"
    app_host: str = Field(default=APP_HOST_DEFAULT, min_length=1)
    app_port: int = Field(default=APP_PORT_DEFAULT, ge=1, le=65535)
    public_mode: bool = False
    cors_origins: str = Field(default="")
    ask_body_max_bytes: int = Field(default=ASK_BODY_MAX_BYTES, ge=1024, le=1_000_000)
    # Opt-in local debug sidecar directory; empty disables writes (prod default).
    # MANUAL_QA_TRACE_DIR remains a legacy env alias.
    debug_trace_dir: str = Field(
        default="",
        validation_alias=AliasChoices(
            "debug_trace_dir",
            "DEBUG_TRACE_DIR",
            "MANUAL_QA_TRACE_DIR",
        ),
    )

    openai_api_key: SecretStr
    openai_model: str = Field(default=OPENAI_MODEL_NAME, min_length=1)
    openai_quality_model: str = Field(default=OPENAI_QUALITY_MODEL_SOL, min_length=1)
    quality_profile: Literal["luna", "sol"] = "luna"
    openai_timeout_seconds: int = Field(default=30, ge=1, le=120)
    demo_spend_cap_usd: float = Field(default=DEMO_SPEND_CAP_USD, ge=0.0, le=10_000.0)
    monthly_spend_cap_usd: float = Field(default=MONTHLY_SPEND_CAP_USD, ge=0.0, le=100_000.0)

    embedding_model: str = Field(default=EMBEDDING_MODEL_NAME, min_length=1)
    embedding_dimensions: int = Field(
        default=EMBEDDING_DIMENSIONS,
        ge=1,
        le=EMBEDDING_DIMENSIONS,
    )
    embedding_batch_size: int = Field(default=32, ge=1, le=32)
    embedding_max_input_tokens: int = Field(default=8192, ge=1, le=8192)
    embedding_max_batch_tokens: int = Field(default=100000, ge=1, le=300000)
    embedding_max_retries: int = Field(default=2, ge=0, le=5)

    default_corpus_name: str = Field(default=DEFAULT_CORPUS_NAME, min_length=1)
    index_retention_previous: int = Field(
        default=INDEX_RETENTION_PREVIOUS,
        ge=0,
        le=10,
    )

    retrieval_dense_prefetch: int = Field(
        default=RETRIEVAL_DENSE_PREFETCH,
        ge=1,
        le=100,
    )
    retrieval_sparse_prefetch: int = Field(
        default=RETRIEVAL_SPARSE_PREFETCH,
        ge=1,
        le=100,
    )
    retrieval_fused_limit: int = Field(
        default=RETRIEVAL_FUSED_LIMIT,
        ge=1,
        le=100,
    )
    max_query_parts: int = Field(
        default=MAX_QUERY_PARTS,
        ge=1,
        le=8,
    )
    retrieval_exact_dense: bool = True
    retrieval_expand_neighbors: int = Field(default=1, ge=0, le=2)
    retrieval_include_parent: bool = True
    evidence_token_budget: int = Field(
        default=EVIDENCE_TOKEN_BUDGET,
        ge=500,
        le=20000,
    )
    query_embedding_lru_size: int = Field(
        default=QUERY_EMBEDDING_LRU_SIZE,
        ge=1,
        le=4096,
    )
    query_embedding_ttl_seconds: int = Field(
        default=QUERY_EMBEDDING_TTL_SECONDS,
        ge=1,
        le=86400,
    )
    analysis_max_output_tokens: int = Field(
        default=ANALYSIS_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    # on = retrieve-first direct grounded (production default). off = FULL only.
    direct_grounded_route: Literal["off", "on"] = "on"
    direct_grounded_max_output_tokens: int = Field(
        default=DIRECT_GROUNDED_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    assessment_token_budget: int = Field(
        default=ASSESSMENT_TOKEN_BUDGET,
        ge=500,
        le=20000,
    )
    assessment_max_output_tokens: int = Field(
        default=ASSESSMENT_MAX_OUTPUT_TOKENS,
        ge=100,
        le=2000,
    )
    answer_max_output_tokens: int = Field(
        default=ANSWER_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    verifier_max_output_tokens: int = Field(
        default=VERIFIER_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    repair_max_output_tokens: int = Field(
        default=REPAIR_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    request_deadline_seconds: int = Field(
        default=REQUEST_DEADLINE_SECONDS,
        ge=5,
        le=120,
    )
    ask_max_active: int = Field(default=ASK_MAX_ACTIVE, ge=1, le=32)
    ask_queue_size: int = Field(default=ASK_QUEUE_SIZE, ge=0, le=64)
    ask_queue_timeout_seconds: int = Field(
        default=ASK_QUEUE_TIMEOUT_SECONDS,
        ge=1,
        le=60,
    )
    memory_token_budget: int = Field(
        default=MEMORY_TOKEN_BUDGET,
        ge=500,
        le=20000,
    )
    summary_max_output_tokens: int = Field(
        default=SUMMARY_MAX_OUTPUT_TOKENS,
        ge=100,
        le=4000,
    )
    summary_trigger_turns: int = Field(
        default=SUMMARY_TRIGGER_TURNS,
        ge=2,
        le=50,
    )
    summary_trigger_tokens: int = Field(
        default=SUMMARY_TRIGGER_TOKENS,
        ge=500,
        le=20000,
    )
    summary_rebuild_after_versions: int = Field(
        default=SUMMARY_REBUILD_AFTER_VERSIONS,
        ge=2,
        le=20,
    )

    @property
    def active_openai_model(self) -> str:
        """Resolve Luna vs optional Sol quality profile without changing Core default."""
        if self.quality_profile == "sol":
            return self.openai_quality_model
        return self.openai_model

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins; empty means same-origin only."""
        if not self.cors_origins.strip():
            return []
        return [part.strip() for part in self.cors_origins.split(",") if part.strip()]

    @field_validator("openai_api_key", mode="before")
    @classmethod
    def _require_nonempty_openai_api_key(cls, value: object) -> object:
        """Reject missing or blank keys so runtime never silent-falls back."""
        if value is None:
            raise ValueError(ERROR_OPENAI_API_KEY_REQUIRED)
        if isinstance(value, SecretStr):
            if not value.get_secret_value().strip():
                raise ValueError(ERROR_OPENAI_API_KEY_REQUIRED)
            return value
        if isinstance(value, str) and not value.strip():
            raise ValueError(ERROR_OPENAI_API_KEY_REQUIRED)
        return value

    @model_validator(mode="after")
    def _forbid_debug_in_public(self) -> Settings:
        """Reject content-bearing debug traces when public_mode is enabled."""
        if self.public_mode and self.debug_trace_dir.strip():
            raise ValueError(ERROR_DEBUG_TRACE_DIR_PUBLIC)
        return self

    @model_validator(mode="after")
    def _retrieval_capacity_covers_parts(self) -> Settings:
        """Reject fused limits that cannot represent every allowed query part."""
        if self.retrieval_fused_limit < self.max_query_parts:
            raise ValueError(
                ERROR_RETRIEVAL_FUSED_LIMIT.format(
                    fused=self.retrieval_fused_limit,
                    parts=self.max_query_parts,
                )
            )
        return self

    @property
    def database_url(self) -> URL:
        """Build a driver URL without manually interpolating credentials."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def migration_database_url(self) -> URL:
        """Use a direct migration connection with optional separate credentials."""
        return self.database_url.set(
            host=self.migration_postgres_host or self.postgres_host,
            port=self.migration_postgres_port or self.postgres_port,
            database=self.migration_postgres_db or self.postgres_db,
            username=self.migration_postgres_user or self.postgres_user,
            password=(
                self.migration_postgres_password.get_secret_value()
                if self.migration_postgres_password
                else self.postgres_password.get_secret_value()
            ),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once so every component uses the same validated configuration."""
    return Settings()
