from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """ScholarsCrib API settings.

    Names follow the backend-port environment table. Bearer JWTs replace
    Auth.js cookies: the Next app should send ``Authorization: Bearer``.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "ScholarsCrib API"
    service_version: str = "0.1.0"
    # Shown as deployment.environment.name in Logfire (development / production).
    environment: str = "development"
    # Kill switch for Logfire export (the test suite turns it off).
    logfire_enabled: bool = True
    database_url: str
    port: int = 8001
    debug: bool = True
    base_dir: Path = Path(__file__).resolve().parent.parent.parent
    reload: bool = True
    db_echo: bool = False
    host: str = "0.0.0.0"
    allowed_origins: list[str] = Field(default_factory=lambda: ["*"])

    auth_secret: str
    admin_auth_secret: str
    # Separate cookie/JWT realm for Tutor Centers (`/center/api/*`).
    tutor_auth_secret: str
    auth_google_id: str | None
    auth_google_secret: str | None
    app_url: str

    paystack_secret_key: str | None

    # Who owns recurring billing: paystack (native Subscriptions) or lago
    # (invoices + charge_authorization). Default is Paystack.
    billing_provider: Literal["paystack", "lago"] = "paystack"
    # Lago Cloud billing (subscriptions / invoices). Empty key disables Lago sync.
    # Only used when billing_provider=lago.
    lago_api_key: str | None = None
    lago_api_url: str = "https://api.getlago.com/api/v1"
    # HMAC secret for Lago webhook verification (preferred over JWT for simplicity).
    lago_hmac_key: str | None = None
    # Free Standard intro length and paid renewal reminder lead times.
    billing_intro_days: int = 30
    billing_reminder_lead_days: str = "7,1"
    billing_grace_days: int = 3
    # Open every gated feature to every student (they are treated as PREMIUM).
    # Stored tiers are untouched; unset to restore normal gating.
    free_access: bool = False

    cloudinary_cloud_name: str | None
    cloudinary_api_key: str | None
    cloudinary_api_secret: str | None

    sdash_base_url: str = "https://www.sdashapi.com/api"
    sdash_access_token: str | None
    aloc_base_url: str = "https://dev.aloc.com.ng/api/v1"
    aloc_api_key: str | None = None
    aloc_fetch_explanations: bool = False
    question_provider: Literal["SDASH", "ALOC"] = "ALOC"
    question_provider_enabled: str

    upstash_redis_rest_url: str | None
    upstash_redis_rest_token: str | None
    redis_url: str | None

    vapid_public_key: str | None = None
    vapid_private_key: str | None
    vapid_subject: str | None
    cron_secret: str | None
    # When true, missing/short CRON_SECRET returns 204 (local/dev). Production
    # should leave this false so misconfigured cron fails closed (503).
    cron_fail_open: bool = False

    resend_api_key: str | None = None
    email_from: str = "noreply@scholarscrib.com"
    # Public origin that serves the logo and icons used in emails. Not app_url:
    # that can be localhost in dev, where a mail client could never load images.
    email_asset_url: str = "https://www.scholarscrib.com"
    frontend_url: str = "https://scholarscrib.vercel.app"

    # AI tutor / RAG (provider-agnostic; switch via provider:model strings)
    ai_tutor_enabled: bool = False
    # Astra answers with A2UI surfaces (cards, charts, quizzes) beside the text.
    # On by default; set a flag to false to fall back to plain text.
    ai_tutor_a2ui_enabled: bool = True
    # The same for the admin and center (tutor-owner) Astras.
    ai_admin_astra_a2ui_enabled: bool = True
    ai_center_astra_a2ui_enabled: bool = True
    llm_model: str = "openai:gpt-4.1-mini"
    llm_grader_model: str | None = None
    # Seconds one model call may take, and how often a failed one is retried.
    llm_timeout_seconds: float = 60
    llm_grader_timeout_seconds: float = 20
    llm_max_retries: int = 2
    # Reasoning effort, for models that support it. Blank uses their default.
    llm_effort: str | None = None
    llm_grader_effort: str | None = None
    embedding_model: str = "openai:text-embedding-3-small"
    reranker_model: str | None = None
    zilliz_uri: str | None = None
    zilliz_token: str | None = None
    milvus_collection: str = "scholarscrib_rag"
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    google_api_key: str | None = None
    cohere_api_key: str | None = None
    langsmith_tracing: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "scholarscrib-tutor"
    ai_tutor_daily_message_limit: int = 50
    rag_retrieve_k: int = 8
    rag_rerank_k: int = 4
    rag_max_rewrite_loops: int = 2
    # Older turns are summarised once the chat the model reads passes this size.
    # Longest a single Astra reply may take.
    astra_run_timeout_seconds: float = 120
    astra_compact_after_tokens: int = 4000
    astra_history_max_tokens: int = 16000
    # TypeSafe Jev decision model (routing / yes-no / grading)
    typesafe_api_key: str | None = None
    typesafe_base_url: str | None = None
    jev_model: str = "jev-latest"
    jev_enabled: bool = True
    jev_confidence_threshold: float = 0.7
    # Topic attribution uses a lower bar than intent routing: a slightly wrong
    # mapping self-corrects over future answers, but a rejected mapping leaves
    # the LearningEvent permanently invisible to the mastery fold.
    jev_attribution_threshold: float = 0.55
    jev_grade_noul_threshold: float = 0.55
    jev_guardrails_enabled: bool = True
    jev_guard_policy: str = "strict"
    jev_guard_review_threshold: float = 0.35
    jev_guard_action_threshold: float = 0.7
    jev_guard_severity_block: float = 2.0

    # Product analytics. Empty token disables capture.
    posthog_project_token: str | None = None
    posthog_host: str = "https://eu.i.posthog.com"
    # Student Astra traces on the same project. Privacy mode is always on.
    posthog_ai_tracing: bool = False

    @model_validator(mode="after")
    def secrets_must_differ(self) -> "Settings":
        if self.auth_secret == self.admin_auth_secret:
            raise ValueError(
                "ADMIN_AUTH_SECRET must be set and must differ from AUTH_SECRET"
            )
        if self.tutor_auth_secret in {self.auth_secret, self.admin_auth_secret}:
            raise ValueError(
                "TUTOR_AUTH_SECRET must be set and must differ from "
                "AUTH_SECRET and ADMIN_AUTH_SECRET"
            )
        return self

    @property
    def billing_enabled(self) -> bool:
        key = (self.paystack_secret_key or "").strip()
        return bool(key) and key != "your-paystack-secret-key"

    @property
    def lago_enabled(self) -> bool:
        key = (self.lago_api_key or "").strip()
        return bool(key) and key != "your-lago-api-key"

    @property
    def billing_reminder_leads(self) -> list[int]:
        return [
            int(part.strip())
            for part in (self.billing_reminder_lead_days or "7,1").split(",")
            if part.strip().isdigit()
        ]

    @property
    def google_enabled(self) -> bool:
        client_id = (self.auth_google_id or "").strip()
        secret = (self.auth_google_secret or "").strip()
        if not client_id or not secret:
            return False
        return (
            client_id != "your-google-client-id"
            and secret != "your-google-client-secret"
        )

    @property
    def cloudinary_enabled(self) -> bool:
        return bool(
            self.cloudinary_cloud_name
            and self.cloudinary_api_key
            and self.cloudinary_api_secret
        )

    @property
    def provider_enabled(self) -> bool:
        return self.question_provider_enabled == "true"

    @property
    def push_enabled(self) -> bool:
        subject = self.vapid_subject or ""
        if not (
            self.vapid_public_key
            and self.vapid_private_key
            and subject
            and self.cron_secret
            and len(self.cron_secret) >= 16
        ):
            return False
        return subject.startswith("mailto:") or subject.startswith("https:")

    @property
    def rag_enabled(self) -> bool:
        return bool(
            self.ai_tutor_enabled
            and self.zilliz_uri
            and self.zilliz_token
            and self.milvus_collection
        )

    @property
    def effective_grader_model(self) -> str:
        return (self.llm_grader_model or self.llm_model).strip()

    @property
    def jev_ready(self) -> bool:
        """True when Jev decisions should be attempted (kill switch + API key)."""
        return bool(self.jev_enabled and (self.typesafe_api_key or "").strip())

    @property
    def jev_guardrails_ready(self) -> bool:
        """True when input/output/tool guardrails should run."""
        return bool(self.jev_ready and self.jev_guardrails_enabled)


settings = Settings()  # type: ignore
