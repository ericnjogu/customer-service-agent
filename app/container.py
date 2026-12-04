import json
import logging
import ssl
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.adapters.credential_store import OpenBaoCredentialStore
from app.adapters.embeddings import LocalHashEmbeddingProvider, OpenAIEmbeddingProvider
from app.adapters.llm import (
    MissingOpenAIWebsiteAnalyzer,
    NoopRuntimeWebSearch,
    NoopWebsiteResearcher,
    TavilyRuntimeWebSearch,
    TavilyWebsiteResearcher,
    create_openai_answer_generator,
    create_openai_question_planner,
    create_openai_website_analyzer,
)
from app.adapters.memory import (
    ExtractiveAnswerGenerator,
    MemoryConversationRepository,
    MemoryOnboardingRepository,
    MemoryRetrievalStore,
    MemoryTenantConfigRepository,
    MemoryTenantRepository,
    RuleBasedQuestionPlanner,
)
from app.adapters.meta_signup import MetaSignupClient
from app.adapters.postgres import (
    PgVectorRetrievalStore,
    PostgresConversationRepository,
    PostgresDatabase,
    PostgresOnboardingRepository,
    PostgresTenantConfigRepository,
    PostgresTenantRepository,
)
from app.adapters.telegram import (
    KubernetesSecretTelegramCredentialResolver,
    KubernetesSecretTelegramSecretWriter,
    TelegramBotApiInfoResolver,
    TelegramBotWebhookRegistrar,
    TelegramCredentialResolver,
    TelegramSecretWriter,
    TelegramSender,
    TelegramWebhookRegistrar,
    TenantAwareTelegramSender,
)
from app.adapters.tenant_cache import (
    MemoryCachedTenantConfigRepository,
    RedisTenantConfigRepository,
    create_redis_client,
)
from app.adapters.whatsapp import (
    KubernetesSecretWhatsAppCredentialResolver,
    OpenBaoWhatsAppCredentialResolver,
    TenantAwareWhatsAppSender,
    WhatsAppCredentialResolver,
    WhatsAppSender,
)
from app.config import Settings
from app.graph import build_service_graph
from app.notifications import LoggingEmailSender, ResendEmailSender
from app.onboarding_jobs import OnboardingJobService
from app.onboarding_sessions import OnboardingSessionService
from app.provider_projects import (
    MetadataOnlyProviderProjectProvisioner,
    OpenAILangSmithProviderProjectProvisioner,
)
from app.whatsapp_connections import PostgresWhatsAppConnections
from app.whatsapp_signup import WhatsAppSignupService

logger = logging.getLogger(__name__)


def create_platform_website_researcher(settings: Settings) -> object:
    provider = settings.platform_web_search_provider.strip().lower()
    if provider in {"", "none", "disabled"}:
        logger.info("Using no-op platform website researcher")
        return NoopWebsiteResearcher()
    if provider == "tavily":
        if not settings.platform_web_search_api_key:
            raise ValueError(
                "AGENT_PLATFORM_WEB_SEARCH_API_KEY is required when "
                "AGENT_PLATFORM_WEB_SEARCH_PROVIDER=tavily"
            )
        logger.info(
            "Using Tavily platform website researcher project_id=%s max_results=%s "
            "timeout_seconds=%s",
            settings.platform_web_search_project_id,
            settings.platform_web_search_max_results,
            settings.platform_web_search_timeout_seconds,
        )
        return TavilyWebsiteResearcher(
            api_key=settings.platform_web_search_api_key,
            project_id=settings.platform_web_search_project_id,
            max_results=settings.platform_web_search_max_results,
            timeout_seconds=settings.platform_web_search_timeout_seconds,
            api_base_url=settings.tavily_api_base_url,
        )
    raise ValueError(
        f"Unsupported platform web search provider: {settings.platform_web_search_provider}"
    )


def create_runtime_web_search(settings: Settings) -> object:
    provider = settings.runtime_web_search_provider.strip().lower()
    if provider in {"", "none", "disabled"}:
        logger.info("Using no-op runtime web search")
        return NoopRuntimeWebSearch()
    if provider == "tavily":
        if not settings.platform_web_search_api_key:
            logger.warning(
                "AGENT_PLATFORM_WEB_SEARCH_API_KEY is required when "
                "AGENT_RUNTIME_WEB_SEARCH_PROVIDER=tavily; runtime web search "
                "fallback will be disabled"
            )
            return NoopRuntimeWebSearch()
        logger.info(
            "Using Tavily runtime web search max_results=%s timeout_seconds=%s",
            settings.platform_web_search_max_results,
            settings.platform_web_search_timeout_seconds,
        )
        return TavilyRuntimeWebSearch(
            api_key=settings.platform_web_search_api_key,
            max_results=settings.platform_web_search_max_results,
            timeout_seconds=settings.platform_web_search_timeout_seconds,
            api_base_url=settings.tavily_api_base_url,
        )
    raise ValueError(
        f"Unsupported runtime web search provider: {settings.runtime_web_search_provider}"
    )


def create_provider_project_provisioner(settings: Settings) -> object:
    provider = settings.provider_project_provisioner.strip().lower()
    if provider in {"", "metadata", "none"}:
        logger.info("Using metadata-only provider project provisioner")
        return MetadataOnlyProviderProjectProvisioner()
    if provider == "api":
        if not settings.openai_admin_key:
            raise ValueError(
                "OPENAI_ADMIN_KEY is required when AGENT_PROVIDER_PROJECT_PROVISIONER=api"
            )
        if not settings.langsmith_api_key:
            raise ValueError(
                "LANGSMITH_API_KEY is required when AGENT_PROVIDER_PROJECT_PROVISIONER=api"
            )
        logger.info(
            "Using OpenAI/LangSmith provider project provisioner "
            "langsmith_endpoint=%s langsmith_workspace_configured=%s",
            settings.langsmith_endpoint,
            bool(settings.langsmith_workspace_id),
        )
        return OpenAILangSmithProviderProjectProvisioner(
            openai_admin_key=settings.openai_admin_key,
            langsmith_api_key=settings.langsmith_api_key,
            langsmith_endpoint=settings.langsmith_endpoint,
            langsmith_workspace_id=settings.langsmith_workspace_id,
        )
    raise ValueError(
        f"Unsupported provider project provisioner: {settings.provider_project_provisioner}"
    )


@dataclass
class Container:
    conversations: object
    tenants: object
    tenant_configs: object
    onboarding: object
    onboarding_jobs: OnboardingJobService
    onboarding_sessions: OnboardingSessionService
    email_sender: object
    website_analyzer: object
    provider_project_provisioner: object
    retrieval: object
    graph: object
    telegram_credentials: TelegramCredentialResolver
    telegram_secret_writer: TelegramSecretWriter
    telegram_webhook_registrar: TelegramWebhookRegistrar
    whatsapp_credentials: WhatsAppCredentialResolver
    telegram_sender: TelegramSender | None = None
    whatsapp_sender: WhatsAppSender | None = None
    database: PostgresDatabase | None = None
    issues: object | None = None
    whatsapp_connections: object | None = None
    whatsapp_signup: object | None = None
    media_archive: object | None = None
    public_business: object | None = None
    credential_http_clients: tuple = ()

    async def close(self) -> None:
        if self.media_archive:
            await self.media_archive.close()
        for client in self.credential_http_clients:
            await client.aclose()
        if self.issues:
            await self.issues.close()
        close_tenant_configs = getattr(self.tenant_configs, "close", None)
        if close_tenant_configs:
            await close_tenant_configs()
        if self.database:
            await self.database.close()


async def create_container(settings: Settings) -> Container:
    if settings.issue_processing_enabled and settings.retrieval_provider != "pgvector":
        raise ValueError(
            "Issue processing requires PostgreSQL: set AGENT_RETRIEVAL_PROVIDER=pgvector "
            "and AGENT_DATABASE_URL, or explicitly set AGENT_ISSUE_PROCESSING_ENABLED=false"
        )
    if settings.issue_processing_enabled and settings.answer_provider != "openai":
        raise ValueError(
            "Issue processing requires AGENT_ANSWER_PROVIDER=openai and OPENAI_API_KEY; "
            "or set AGENT_ISSUE_PROCESSING_ENABLED=false"
        )
    database = None
    logger.info(
        "Creating app container with retrieval_provider=%s embedding_provider=%s "
        "embedding_dimensions=%s",
        settings.retrieval_provider,
        settings.embedding_provider,
        settings.embedding_dimensions,
    )

    if settings.embedding_provider == "local":
        embeddings = LocalHashEmbeddingProvider(settings.embedding_dimensions)
    elif settings.embedding_provider == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when AGENT_EMBEDDING_PROVIDER=openai")
        embeddings = OpenAIEmbeddingProvider(
            api_key=settings.openai_api_key,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    else:
        raise ValueError(f"Unsupported embedding provider: {settings.embedding_provider}")

    if settings.retrieval_provider == "pgvector":
        database_connect_kwargs: dict[str, object] = {}
        if settings.database_secret_arn:
            if not settings.database_host:
                raise ValueError("AGENT_DATABASE_HOST is required with AGENT_DATABASE_SECRET_ARN")
            import boto3
            from botocore.config import Config

            secrets = boto3.client(
                "secretsmanager",
                region_name=settings.aws_region,
                config=Config(
                    retries={"total_max_attempts": 3, "mode": "adaptive"},
                    connect_timeout=5,
                    read_timeout=10,
                ),
            )
            secret = secrets.get_secret_value(SecretId=settings.database_secret_arn)
            credentials = json.loads(secret["SecretString"])
            database_connect_kwargs = {
                "host": settings.database_host,
                "port": settings.database_port,
                "database": settings.database_name,
                "user": credentials["username"],
                "password": credentials["password"],
                "ssl": "require",
            }
        elif not settings.database_url:
            raise ValueError(
                "AGENT_DATABASE_URL or AGENT_DATABASE_SECRET_ARN is required when using pgvector"
            )
        database = PostgresDatabase(
            settings.database_url,
            embedding_dimensions=embeddings.dimensions,
            connect_kwargs=database_connect_kwargs,
        )
        await database.initialize()
        conversations = PostgresConversationRepository(database)
        tenants = PostgresTenantRepository(database)
        tenant_configs = PostgresTenantConfigRepository(
            database,
            default_vector_collection=settings.vector_collection,
        )
        onboarding = PostgresOnboardingRepository(database)
        retrieval = PgVectorRetrievalStore(database, embeddings)
    elif settings.retrieval_provider == "memory":
        conversations = MemoryConversationRepository()
        tenants = MemoryTenantRepository()
        tenant_configs = MemoryTenantConfigRepository(
            default_vector_collection=settings.vector_collection,
        )
        onboarding = MemoryOnboardingRepository()
        retrieval = MemoryRetrievalStore()
    else:
        raise ValueError(f"Unsupported retrieval provider: {settings.retrieval_provider}")

    if settings.tenant_config_cache_provider == "redis":
        if not settings.redis_url:
            raise ValueError(
                "AGENT_REDIS_URL is required when AGENT_TENANT_CONFIG_CACHE_PROVIDER=redis"
            )
        tenant_configs = RedisTenantConfigRepository(
            tenant_configs,
            create_redis_client(
                settings.redis_url,
                iam_cache_name=(settings.redis_iam_cache_name if settings.redis_iam_auth else None),
                iam_username=(settings.redis_iam_username if settings.redis_iam_auth else None),
                aws_region=settings.aws_region,
            ),
            ttl_seconds=settings.tenant_config_cache_ttl_seconds,
        )
    elif settings.tenant_config_cache_provider == "memory":
        tenant_configs = MemoryCachedTenantConfigRepository(tenant_configs)
    else:
        raise ValueError(
            f"Unsupported tenant config cache provider: {settings.tenant_config_cache_provider}"
        )

    await conversations.initialize()
    await tenants.initialize()
    await tenant_configs.initialize()
    await onboarding.initialize()
    whatsapp_connections = None
    whatsapp_signup = None
    media_archive = None
    public_business = None
    credential_http_clients = ()
    vault_credentials = None
    if database:
        whatsapp_connections = PostgresWhatsAppConnections(database.pool)
        await whatsapp_connections.initialize()
    if settings.onboarding_whatsapp_enabled and not settings.openbao_url:
        raise ValueError("WhatsApp signup requires AGENT_OPENBAO_URL and completed vault bootstrap")
    if settings.openbao_url:
        if not whatsapp_connections or (
            not settings.openbao_url.startswith("https://")
            and settings.deployment_environment != "test"
        ):
            raise ValueError("OpenBao requires PostgreSQL and an HTTPS AGENT_OPENBAO_URL")
        required = (
            settings.meta_app_id,
            settings.meta_app_secret,
            settings.meta_signup_configuration_id,
            settings.meta_webhook_verification_token,
        )
        if not all(required):
            raise ValueError("OpenBao WhatsApp requires Meta app, signup and webhook configuration")
        vault_http = httpx.AsyncClient(
            base_url=settings.openbao_url,
            timeout=10,
            verify=ssl.create_default_context(cafile=settings.openbao_ca_file),
        )
        if (
            settings.deployment_environment != "test"
            and settings.meta_graph_api_base_url != "https://graph.facebook.com"
        ):
            raise ValueError("Meta Graph endpoint overrides are allowed only in tests")
        meta_http = httpx.AsyncClient(base_url=settings.meta_graph_api_base_url, timeout=20)
        credential_http_clients = (vault_http, meta_http)
        vault_credentials = OpenBaoCredentialStore(
            vault_http,
            role=settings.openbao_role,
            jwt_path=Path(settings.openbao_jwt_path),
            mount=settings.openbao_mount,
        )
        whatsapp_signup = WhatsAppSignupService(
            whatsapp_connections,
            vault_credentials,
            MetaSignupClient(
                meta_http,
                app_id=settings.meta_app_id,
                app_secret=settings.meta_app_secret,
                version=settings.meta_graph_api_version,
                webhook_url=(
                    f"{settings.public_webhook_api_url}/webhooks/whatsapp"
                    if settings.public_webhook_api_url
                    else None
                ),
                webhook_verify_token=settings.meta_webhook_verification_token,
            ),
            mode=settings.onboarding_whatsapp_mode,
            attempt_ttl_minutes=settings.onboarding_whatsapp_attempt_ttl_minutes,
        )
        from app.adapters.google_drive import GoogleDrive
        from app.media_archive import MediaArchive

        google = None
        if bool(settings.google_drive_client_id) != bool(settings.google_drive_client_secret):
            raise ValueError(
                "Configure both AGENT_GOOGLE_DRIVE_CLIENT_ID and AGENT_GOOGLE_DRIVE_CLIENT_SECRET"
            )
        if settings.google_drive_client_id:
            if settings.google_drive_test_base_url and settings.deployment_environment != "test":
                raise ValueError("Google endpoint overrides are allowed only in tests")
            google_http = httpx.AsyncClient(timeout=60, follow_redirects=False)
            credential_http_clients += (google_http,)
            google = GoogleDrive(
                google_http,
                settings.google_drive_client_id,
                settings.google_drive_client_secret,
                settings.web_public_base_url.rstrip("/") + "/api/onboarding/drive/callback",
                test_base_url=settings.google_drive_test_base_url,
            )
        media_archive = MediaArchive(database.pool, vault_credentials, google, settings, meta_http)
        await media_archive.initialize()
        from datetime import timedelta
        from functools import partial

        from pgqueuer import DatabaseRetryEntrypointExecutor

        from app.public_business import ENTRYPOINT, PublicBusinessPages

        public_business = PublicBusinessPages(
            database.pool, vault_credentials, whatsapp_signup.meta, settings.web_public_base_url
        )
        media_archive.manager.entrypoint(
            ENTRYPOINT,
            concurrency_limit=1,
            on_failure="hold",
            executor_factory=partial(
                DatabaseRetryEntrypointExecutor, max_attempts=4, initial_delay=timedelta(seconds=5)
            ),
        )(public_business.process)
    await retrieval.initialize()

    logger.info(f"answer provider '{settings.answer_provider}'")
    if settings.answer_provider == "extractive":
        logger.info("using no-op answer generator")
        generator = ExtractiveAnswerGenerator()
    elif settings.answer_provider == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when AGENT_ANSWER_PROVIDER=openai")
        logger.info("using openai answer generator")
        generator = create_openai_answer_generator(
            api_key=settings.openai_api_key,
            model=settings.llm_model,
            temperature=settings.llm_temperature,
            base_url=settings.openai_base_url,
        )
    else:
        raise ValueError(f"Unsupported answer provider: {settings.answer_provider}")

    logger.info("question planner provider '%s'", settings.question_planner_provider)
    if settings.question_planner_provider == "rules":
        question_planner = RuleBasedQuestionPlanner()
    elif settings.question_planner_provider == "llm":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when AGENT_QUESTION_PLANNER_PROVIDER=llm")
        question_planner = create_openai_question_planner(
            api_key=settings.openai_api_key,
            model=settings.llm_model,
            temperature=0.0,
            base_url=settings.openai_base_url,
        )
    else:
        raise ValueError(
            f"Unsupported question planner provider: {settings.question_planner_provider}"
        )

    issues = None
    if settings.issue_processing_enabled:
        from app.adapters.issues import PostgresIssueRepository
        from app.issues import IssueService

        issue_repository = PostgresIssueRepository(database)
        await issue_repository.initialize()
        issues = IssueService(
            issue_repository,
            embeddings,
            generator,
            tenant_configs,
            settings.embedding_model,
            concurrency=settings.issue_processing_concurrency,
        )

    graph = build_service_graph(
        conversations,
        tenant_configs,
        retrieval,
        generator,
        question_planner,
        settings.confidence_threshold,
        settings.conversation_history_max_messages,
        settings.greeting_lapse_minutes,
        create_runtime_web_search(settings),
        settings.kb_chunk_size,
        settings.kb_chunk_overlap,
        onboarding,
        issues,
    )
    if settings.email_provider == "log":
        logger.info("Using logging email provider")
        email_sender = LoggingEmailSender()
    elif settings.email_provider == "resend":
        if not settings.resend_api_key:
            raise ValueError("RESEND_API_KEY is required when AGENT_EMAIL_PROVIDER=resend")
        if not settings.email_from:
            raise ValueError(
                "AGENT_EMAIL_FROM is required when AGENT_EMAIL_PROVIDER=resend "
                "(Helm value: email.from; local deploy variable: AGENT_EMAIL_FROM)"
            )
        logger.info(
            "Using Resend email provider from_email=%s review_email_configured=%s",
            settings.email_from,
            bool(settings.onboarding_review_email),
        )
        email_sender = ResendEmailSender(
            api_key=settings.resend_api_key,
            from_email=settings.email_from,
            api_base_url=settings.resend_api_base_url,
        )
    else:
        raise ValueError(f"Unsupported email provider: {settings.email_provider}")

    provider_project_provisioner = create_provider_project_provisioner(settings)
    telegram_secret_writer = KubernetesSecretTelegramSecretWriter(
        namespace=settings.telegram_secret_namespace,
        bot_token_key=settings.telegram_bot_token_secret_key,
        webhook_secret_token_key=settings.telegram_webhook_secret_token_secret_key,
    )
    telegram_webhook_registrar = TelegramBotWebhookRegistrar(
        public_base_url=settings.public_webhook_api_url,
        api_base_url=settings.telegram_api_base_url,
    )
    telegram_bot_info_resolver = TelegramBotApiInfoResolver(
        api_base_url=settings.telegram_api_base_url,
    )
    onboarding_jobs = OnboardingJobService(
        onboarding=onboarding,
        tenants=tenants,
        tenant_configs=tenant_configs,
        retrieval=retrieval,
        provider_project_provisioner=provider_project_provisioner,
        telegram_secret_writer=telegram_secret_writer,
        telegram_webhook_registrar=telegram_webhook_registrar,
        telegram_bot_info_resolver=telegram_bot_info_resolver,
        email_sender=email_sender,
        onboarding_review_email=settings.onboarding_review_email,
        kb_chunk_size=settings.kb_chunk_size,
        kb_chunk_overlap=settings.kb_chunk_overlap,
    )
    logger.info(
        "onboarding website analysis provider '%s'",
        settings.onboarding_website_analysis_provider,
    )
    if settings.onboarding_website_analysis_provider == "openai":
        if not settings.openai_api_key:
            logger.warning(
                "OPENAI_API_KEY is not configured; onboarding website analysis "
                "will fail when requested"
            )
            website_analyzer = MissingOpenAIWebsiteAnalyzer()
        else:
            website_researcher = create_platform_website_researcher(settings)
            website_analyzer = create_openai_website_analyzer(
                api_key=settings.openai_api_key,
                model=settings.llm_model,
                website_researcher=website_researcher,
                fetch_timeout_seconds=settings.onboarding_website_fetch_timeout_seconds,
                base_url=settings.openai_base_url,
            )
    else:
        raise ValueError(
            "Unsupported onboarding website analysis provider: "
            f"{settings.onboarding_website_analysis_provider}"
        )
    onboarding_sessions = OnboardingSessionService(
        onboarding=onboarding,
        onboarding_jobs=onboarding_jobs,
        tenants=tenants,
        email_sender=email_sender,
        website_analyzer=website_analyzer,
        settings=settings,
    )
    if settings.telegram_credential_provider == "kubernetes":
        telegram_credentials = KubernetesSecretTelegramCredentialResolver(
            tenant_configs=tenant_configs,
            namespace=settings.telegram_secret_namespace,
            bot_token_key=settings.telegram_bot_token_secret_key,
            webhook_secret_token_key=settings.telegram_webhook_secret_token_secret_key,
        )
    else:
        raise ValueError(
            f"Unsupported Telegram credential provider: {settings.telegram_credential_provider}"
        )
    telegram_sender = TenantAwareTelegramSender(
        telegram_credentials,
        api_base_url=settings.telegram_api_base_url,
    )
    whatsapp_credentials = KubernetesSecretWhatsAppCredentialResolver(
        tenant_configs=tenant_configs,
        namespace=settings.whatsapp_secret_namespace,
        access_token_key=settings.whatsapp_access_token_secret_key,
        phone_number_id_key=settings.whatsapp_phone_number_id_secret_key,
        verify_token_key=settings.whatsapp_verify_token_secret_key,
        graph_api_version_key=settings.whatsapp_graph_api_version_secret_key,
        default_graph_api_version=settings.whatsapp_graph_api_version,
    )
    if vault_credentials:
        whatsapp_credentials = OpenBaoWhatsAppCredentialResolver(
            whatsapp_connections,
            vault_credentials,
            settings.meta_graph_api_version,
        )
    whatsapp_sender = TenantAwareWhatsAppSender(whatsapp_credentials, tenant_configs)
    onboarding_jobs.whatsapp_connections = whatsapp_connections
    onboarding_sessions.whatsapp_connections = whatsapp_connections
    return Container(
        conversations=conversations,
        tenants=tenants,
        tenant_configs=tenant_configs,
        onboarding=onboarding,
        onboarding_jobs=onboarding_jobs,
        onboarding_sessions=onboarding_sessions,
        email_sender=email_sender,
        website_analyzer=website_analyzer,
        provider_project_provisioner=provider_project_provisioner,
        retrieval=retrieval,
        graph=graph,
        telegram_credentials=telegram_credentials,
        telegram_secret_writer=telegram_secret_writer,
        telegram_webhook_registrar=telegram_webhook_registrar,
        whatsapp_credentials=whatsapp_credentials,
        telegram_sender=telegram_sender,
        whatsapp_sender=whatsapp_sender,
        database=database,
        issues=issues,
        whatsapp_connections=whatsapp_connections,
        whatsapp_signup=whatsapp_signup,
        media_archive=media_archive,
        public_business=public_business,
        credential_http_clients=credential_http_clients,
    )
