import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.adapters.meta_signup import verify_meta_signature
from app.adapters.telegram import telegram_reply_text, telegram_update_to_incoming_message
from app.adapters.whatsapp import whatsapp_reply_text, whatsapp_update_to_incoming_messages
from app.api.browser_recovery import router as browser_recovery_router
from app.api.media_archive import router as media_archive_router
from app.api.onboarding_jobs import router as onboarding_jobs_router
from app.api.onboarding_sessions import router as onboarding_sessions_router
from app.api.tenants import router as tenants_router
from app.api.whatsapp_signup import router as whatsapp_signup_router
from app.config import get_settings
from app.container import create_container
from app.graph import invoke_service_graph
from app.models import (
    ConversationRecord,
    ConversationStateUpdate,
    IncomingMessage,
    ServiceReply,
)
from app.observability import (
    configure_tracing,
    install_log_trace_context,
    set_tenant_trace_attributes,
    shutdown_tracing,
)
from app.public_business import router as public_business_router

logger = logging.getLogger(__name__)
ERROR_ID_HEADER = "X-Error-Id"
SDK_LOGGERS_WITH_SENSITIVE_DEBUG_OUTPUT = (
    "boto3",
    "botocore",
    "httpcore",
    "httpx",
    "litellm",
    "openai",
    "s3transfer",
    "urllib3",
)


class HealthzAccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if "/healthz" in str(record.msg):
            return False

        if isinstance(record.args, dict):
            return not any("/healthz" in str(value) for value in record.args.values())

        if isinstance(record.args, tuple):
            return not any("/healthz" in str(value) for value in record.args)

        return "/healthz" not in str(record.args)


def configure_logging(log_level: str, log_format: str) -> None:
    install_log_trace_context()
    logging.basicConfig(
        level=log_level,
        format=log_format,
        style="{",
    )

    uvicorn_access_logger = logging.getLogger("uvicorn.access")
    uvicorn_access_logger.addFilter(HealthzAccessLogFilter())

    # SDK debug records can contain request headers, signed requests, tokens, prompts,
    # and response bodies. Keep application debugging enabled without exporting those
    # records to the shared container log pipeline.
    for logger_name in SDK_LOGGERS_WITH_SENSITIVE_DEBUG_OUTPUT:
        logging.getLogger(logger_name).setLevel(logging.WARNING)


def parse_cors_origins(value: str) -> list[str]:
    origins = [origin.strip() for origin in value.split(",") if origin.strip()]
    return origins or ["*"]


def new_error_id() -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"ERR-{timestamp}-{secrets.token_hex(4).upper()}"


def internal_error_payload(error_id: str) -> dict[str, str]:
    return {
        "detail": f"An internal error has occurred. Reference: {error_id}",
        "error_id": error_id,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    logging.getLogger(__name__).info(
        "Starting %s with configured log level=%s",
        settings.app_name,
        settings.log_level,
    )
    app.state.container = await create_container(settings)
    try:
        if app.state.container.issues:
            await app.state.container.issues.start()
        if app.state.container.media_archive:
            await app.state.container.media_archive.start()
        yield
    finally:
        await app.state.container.close()
        shutdown_tracing(app.state.tracer_provider)


app = FastAPI(title="Customer Service Agent", version="0.1.0", lifespan=lifespan)
settings = get_settings()
app.state.tracer_provider = configure_tracing(app, settings)
app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_cors_origins(settings.cors_allow_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(onboarding_jobs_router)
app.include_router(onboarding_sessions_router)
app.include_router(tenants_router)
app.include_router(whatsapp_signup_router)
app.include_router(media_archive_router)
app.include_router(browser_recovery_router)

app.include_router(public_business_router)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    headers = dict(exc.headers or {})

    if exc.status_code < 500:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=headers,
        )

    error_id = new_error_id()
    headers[ERROR_ID_HEADER] = error_id
    logger.error(
        "HTTPException returned internal error error_id=%s method=%s path=%s "
        "status_code=%s detail=%s",
        error_id,
        request.method,
        request.url.path,
        exc.status_code,
        exc.detail,
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=internal_error_payload(error_id),
        headers=headers,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    error_id = new_error_id()
    logger.exception(
        "Unhandled internal error error_id=%s method=%s path=%s",
        error_id,
        request.method,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content=internal_error_payload(error_id),
        headers={
            ERROR_ID_HEADER: error_id,
        },
    )


@app.get("/healthz")
async def health(request: Request) -> dict[str, str]:
    issues = request.app.state.container.issues
    if issues and issues.task and issues.task.done():
        raise HTTPException(status_code=503, detail="Issue worker is not running")
    return {"status": "ok"}


@app.post("/messages/customer", response_model=ServiceReply)
async def receive_customer_message(
    message: IncomingMessage,
    request: Request,
    x_agent_tenant_id: str | None = Header(default=None),
) -> ServiceReply:
    settings = get_settings()
    message = with_tenant(message, x_agent_tenant_id, settings.default_tenant_id)
    set_tenant_trace_attributes(message.tenant_id)
    reply = await invoke_service_graph(
        request.app.state.container.graph,
        message,
        request.app.state.container.tenant_configs,
    )
    if request.app.state.container.issues:
        await request.app.state.container.issues.delivered(message, "unknown")
    return reply


@app.post("/webhooks/synthetic", response_model=ServiceReply)
async def synthetic_webhook(
    message: IncomingMessage,
    request: Request,
    x_agent_tenant_id: str | None = Header(default=None),
) -> ServiceReply:
    settings = get_settings()
    message = with_tenant(message, x_agent_tenant_id, settings.default_tenant_id)
    set_tenant_trace_attributes(message.tenant_id)
    reply = await invoke_service_graph(
        request.app.state.container.graph,
        message,
        request.app.state.container.tenant_configs,
    )
    if request.app.state.container.issues:
        await request.app.state.container.issues.delivered(message, "unknown")
    return reply


@app.post("/webhooks/telegram")
async def telegram_webhook(
    update: dict,
    request: Request,
    tenant_id: str | None = Query(default=None),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
    x_agent_tenant_id: str | None = Header(default=None),
) -> dict:
    settings = get_settings()
    resolved_tenant_id = tenant_id or x_agent_tenant_id or settings.default_tenant_id
    set_tenant_trace_attributes(resolved_tenant_id)
    telegram_credentials = await request.app.state.container.telegram_credentials.resolve(
        resolved_tenant_id
    )
    if (
        telegram_credentials.webhook_secret_token
        and x_telegram_bot_api_secret_token != telegram_credentials.webhook_secret_token
    ):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret token")

    message = telegram_update_to_incoming_message(update)
    if message is None:
        return {"ok": True, "ignored": True}

    message = with_tenant(message, resolved_tenant_id, settings.default_tenant_id)
    reply = await invoke_service_graph(
        request.app.state.container.graph,
        message,
        request.app.state.container.tenant_configs,
    )
    telegram_sender = request.app.state.container.telegram_sender
    outcome = "unknown"
    try:
        if telegram_sender:
            await telegram_sender.send_message(
                message.external_chat_id,
                telegram_reply_text(reply),
                tenant_id=message.tenant_id,
            )
            outcome = "accepted"
    except Exception:
        outcome = "failed"
        raise
    finally:
        if request.app.state.container.issues:
            await request.app.state.container.issues.delivered(message, outcome)

    return {"ok": True, "reply": reply.model_dump(mode="json")}


@app.get("/webhooks/whatsapp")
async def verify_whatsapp_webhook(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
) -> Response:
    request.scope["query_string"] = b""  # Never log Meta's webhook verification token.
    settings = get_settings()
    verification_token = settings.meta_webhook_verification_token
    if (
        hub_mode == "subscribe"
        and hub_challenge
        and verification_token
        and hub_verify_token
        and secrets.compare_digest(hub_verify_token, verification_token.get_secret_value())
    ):
        return Response(content=hub_challenge, media_type="text/plain")

    raise HTTPException(status_code=403, detail="Invalid WhatsApp webhook verification token")


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(
    request: Request,
) -> dict:
    settings = get_settings()
    body = await request.body()
    if not verify_meta_signature(
        body,
        request.headers.get("x-hub-signature-256"),
        settings.meta_app_secret.get_secret_value() if settings.meta_app_secret else "",
    ):
        raise HTTPException(403, "Invalid WhatsApp webhook signature")
    try:
        update = await request.json()
        entries = update.get("entry", [])
        if not isinstance(entries, list):
            raise ValueError()
    except (ValueError, AttributeError):
        raise HTTPException(400, "Invalid WhatsApp webhook payload") from None
    container = request.app.state.container
    repository = container.whatsapp_connections
    if not repository:
        raise HTTPException(503, "WhatsApp routing unavailable")
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        waba_id = str(entry.get("id", ""))
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value", {})
            if not isinstance(value, dict) or not isinstance(value.get("metadata"), dict):
                continue
            phone_id = str(value["metadata"].get("phone_number_id", ""))
            if not waba_id or not phone_id:
                continue
            if change.get("field") in {"history", "smb_message_echoes"}:
                from app.whatsapp_coexistence import handle_coexistence

                await handle_coexistence(repository, waba_id, phone_id, change["field"], value)
                continue
            if change.get("field") not in {None, "messages"}:
                continue
            tenant = await repository.resolve_active(waba_id, phone_id)
            if tenant and getattr(container, "media_archive", None):
                from app.whatsapp_coexistence import handle_coexistence

                await handle_coexistence(repository, waba_id, phone_id, "messages", value)
            messages = whatsapp_update_to_incoming_messages({"entry": [{"changes": [change]}]})
            for message in messages:
                claimed = await repository.claim_message(
                    waba_id,
                    phone_id,
                    message.event_id,
                    active=bool(tenant),
                )
                if not claimed or not tenant:
                    continue
                message = message.model_copy(update={"tenant_id": tenant})
                if await repository.is_paused(waba_id, phone_id, message.external_chat_id):
                    from app.models import StoredMessage

                    conversation = await container.conversations.get_or_create(message)
                    await container.conversations.save_message(
                        StoredMessage(
                            tenant_id=tenant,
                            conversation_id=conversation.id,
                            event_id=message.event_id,
                            sender_type="CUSTOMER",
                            body=message.text,
                        )
                    )
                    await repository.pool.execute(
                        "UPDATE whatsapp_webhook_receipts SET status='ignored',updated_at=now() "
                        "WHERE waba_id=$1 AND phone_number_id=$2 AND message_id=$3",
                        waba_id,
                        phone_id,
                        message.event_id,
                    )
                    continue
                outcome = "unknown"
                receipt_status = "failed"
                sending = False
                try:
                    set_tenant_trace_attributes(tenant)
                    reply = await invoke_service_graph(
                        container.graph, message, container.tenant_configs
                    )
                    if not container.whatsapp_sender:
                        raise RuntimeError("WhatsApp sender unavailable")
                    async with repository.delivery_lock(waba_id, phone_id):
                        if await repository.is_paused(waba_id, phone_id, message.external_chat_id):
                            receipt_status = "ignored"
                            outcome = "failed"
                            continue
                        sending = True
                        await container.whatsapp_sender.send_message(
                            message.external_chat_id,
                            whatsapp_reply_text(reply),
                            tenant_id=tenant,
                        )
                    outcome = "accepted"
                    receipt_status = "sent"
                except Exception:
                    # A transport timeout does not prove Meta rejected the send.
                    outcome = "unknown" if sending else "failed"
                    logger.warning("WhatsApp event processing failed; retained for diagnosis")
                finally:
                    await repository.pool.execute(
                        "UPDATE whatsapp_webhook_receipts SET status=$4,updated_at=now() "
                        "WHERE waba_id=$1 AND phone_number_id=$2 AND message_id=$3",
                        waba_id,
                        phone_id,
                        message.event_id,
                        receipt_status,
                    )
                    if container.issues:
                        try:
                            await container.issues.delivered(message, outcome)
                        except Exception:
                            logger.warning("WhatsApp delivery bookkeeping failed")
    return {"ok": True}


@app.get("/conversations/{conversation_id}", response_model=ConversationRecord)
async def get_conversation(conversation_id: UUID, request: Request) -> ConversationRecord:
    conversation = await request.app.state.container.conversations.get_by_id(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@app.patch("/conversations/{conversation_id}/state", response_model=ConversationRecord)
async def update_conversation_state(
    conversation_id: UUID,
    update: ConversationStateUpdate,
    request: Request,
) -> ConversationRecord:
    try:
        return await request.app.state.container.conversations.update_state(
            conversation_id,
            state=update.state,
            reason=update.reason,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Conversation not found") from None


def with_tenant(
    message: IncomingMessage,
    tenant_id: str | None,
    default_tenant_id: str,
) -> IncomingMessage:
    message_tenant_id = message.tenant_id.strip() or "default"
    selected_tenant_id = tenant_id or (
        default_tenant_id if message_tenant_id == "default" else message_tenant_id
    )
    normalized_tenant_id = selected_tenant_id.strip() or "default"
    if normalized_tenant_id == message.tenant_id:
        return message
    return message.model_copy(update={"tenant_id": normalized_tenant_id})
