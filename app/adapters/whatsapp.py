import base64
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from app.adapters.secret_transport import secret_transport
from app.models import IncomingMessage, ServiceReply
from app.ports import TenantConfigRepository
from app.whatsapp_identity import is_bsuid, message_identity, whatsapp_identity

logger = logging.getLogger(__name__)


class WhatsAppSender(Protocol):
    async def send_message(
        self,
        to: str,
        text: str,
        tenant_id: str = "default",
    ) -> None: ...


@dataclass(frozen=True)
class WhatsAppCredentials:
    access_token: str | None = field(default=None, repr=False)
    phone_number_id: str | None = None
    verify_token: str | None = field(default=None, repr=False)
    graph_api_version: str = "v20.0"


class WhatsAppCredentialResolver(Protocol):
    async def resolve(self, tenant_id: str) -> WhatsAppCredentials: ...


class OpenBaoWhatsAppCredentialResolver:
    def __init__(self, connections, store, graph_api_version: str):
        self.connections = connections
        self.store = store
        self.graph_api_version = graph_api_version

    async def resolve(self, tenant_id: str) -> WhatsAppCredentials:
        connection = await self.connections.for_tenant(tenant_id)
        if connection is None:
            raise RuntimeError("No active WhatsApp connection for tenant")
        value = await self.store.read(connection.connection_id)
        return WhatsAppCredentials(
            access_token=value.access_token.get_secret_value(),
            phone_number_id=connection.phone_number_id,
            graph_api_version=self.graph_api_version,
        )


class WhatsAppCloudClient:
    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        graph_api_version: str = "v20.0",
    ) -> None:
        self.access_token = access_token
        self.phone_number_id = phone_number_id
        self.graph_api_version = graph_api_version

    async def send_message(self, to: str, text: str) -> None:
        with secret_transport():
            await self._send_message(to, text)

    async def _send_message(self, to: str, text: str) -> None:
        if whatsapp_identity(to) is None:
            raise ValueError("Invalid WhatsApp recipient identifier")
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                (
                    f"https://graph.facebook.com/{self.graph_api_version}/"
                    f"{self.phone_number_id}/messages"
                ),
                headers={"Authorization": f"Bearer {self.access_token}"},
                json={
                    "messaging_product": "whatsapp",
                    ("recipient" if is_bsuid(to) else "to"): to,
                    "type": "text",
                    "text": {"body": text},
                },
            )
            response.raise_for_status()


class KubernetesSecretWhatsAppCredentialResolver:
    def __init__(
        self,
        *,
        tenant_configs: TenantConfigRepository,
        namespace: str | None = None,
        access_token_key: str = "WHATSAPP_ACCESS_TOKEN",
        phone_number_id_key: str = "WHATSAPP_PHONE_NUMBER_ID",
        verify_token_key: str = "WHATSAPP_VERIFY_TOKEN",
        graph_api_version_key: str = "WHATSAPP_GRAPH_API_VERSION",
        default_graph_api_version: str = "v20.0",
        api_server: str = "https://kubernetes.default.svc",
        service_account_token_path: str = (
            "/var/run/secrets/kubernetes.io/serviceaccount/token"
        ),
        service_account_ca_path: str = (
            "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
        ),
        namespace_path: str = "/var/run/secrets/kubernetes.io/serviceaccount/namespace",
    ) -> None:
        self.tenant_configs = tenant_configs
        self.namespace = namespace or read_optional_text(namespace_path)
        self.access_token_key = access_token_key
        self.phone_number_id_key = phone_number_id_key
        self.verify_token_key = verify_token_key
        self.graph_api_version_key = graph_api_version_key
        self.default_graph_api_version = default_graph_api_version
        self.api_server = api_server.rstrip("/")
        self.service_account_token_path = service_account_token_path
        self.service_account_ca_path = service_account_ca_path
        self.cache: dict[str, WhatsAppCredentials] = {}

    async def resolve(self, tenant_id: str) -> WhatsAppCredentials:
        tenant_config = await self.tenant_configs.get(tenant_id)
        secret_name = tenant_config.whatsapp_secret_name
        if not secret_name:
            logger.info(
                "Skipping WhatsApp credential lookup because tenant_id=%s has no "
                "whatsapp_secret_name configured",
                tenant_id,
            )
            return WhatsAppCredentials(graph_api_version=self.default_graph_api_version)

        if secret_name in self.cache:
            return self.cache[secret_name]

        credentials = await self._read_secret(secret_name)
        self.cache[secret_name] = credentials
        return credentials

    async def _read_secret(self, secret_name: str) -> WhatsAppCredentials:
        if not self.namespace:
            raise RuntimeError("Kubernetes namespace is required to read WhatsApp Secret")

        token = read_optional_text(self.service_account_token_path)
        if not token:
            raise RuntimeError("Kubernetes service account token is required to read Secret")

        verify: str | bool = (
            self.service_account_ca_path
            if Path(self.service_account_ca_path).exists()
            else True
        )
        url = (
            f"{self.api_server}/api/v1/namespaces/{self.namespace}/secrets/"
            f"{secret_name}"
        )
        async with httpx.AsyncClient(timeout=10.0, verify=verify) as client:
            response = await client.get(
                url,
                headers={"authorization": f"Bearer {token}"},
            )
            response.raise_for_status()

        data = response.json().get("data", {})
        if not isinstance(data, dict):
            data = {}

        credentials = WhatsAppCredentials(
            access_token=decode_secret_value(data, self.access_token_key),
            phone_number_id=decode_secret_value(data, self.phone_number_id_key),
            verify_token=decode_secret_value(data, self.verify_token_key),
            graph_api_version=(
                decode_secret_value(data, self.graph_api_version_key)
                or self.default_graph_api_version
            ),
        )
        if not credentials.access_token:
            raise RuntimeError(
                f"WhatsApp Secret {secret_name!r} does not contain "
                f"{self.access_token_key!r}"
            )
        if not credentials.phone_number_id:
            raise RuntimeError(
                f"WhatsApp Secret {secret_name!r} does not contain "
                f"{self.phone_number_id_key!r}"
            )
        logger.info("Loaded tenant WhatsApp credentials from Secret %s", secret_name)
        return credentials


class TenantAwareWhatsAppSender:
    def __init__(
        self, credentials: WhatsAppCredentialResolver, tenant_configs: TenantConfigRepository
    ) -> None:
        self.credentials = credentials
        self.tenant_configs = tenant_configs

    async def send_message(
        self,
        to: str,
        text: str,
        tenant_id: str = "default",
    ) -> None:
        credentials = await self.credentials.resolve(tenant_id)
        if not credentials.access_token or not credentials.phone_number_id:
            logger.info("Skipping WhatsApp reply because no credentials are configured")
            return

        client = WhatsAppCloudClient(
            credentials.access_token,
            credentials.phone_number_id,
            credentials.graph_api_version,
        )
        config = await self.tenant_configs.get(tenant_id)
        await client.send_message(to, f"{config.bot_response_prefix}\n{text}")


def whatsapp_update_to_incoming_messages(update: dict) -> list[IncomingMessage]:
    messages: list[IncomingMessage] = []

    for entry in update.get("entry", []):
        if not isinstance(entry, dict):
            continue

        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue

            value = change.get("value")
            if not isinstance(value, dict):
                continue

            contact_names = whatsapp_contact_names_by_id(value)
            raw_messages = value.get("messages")
            if not isinstance(raw_messages, list):
                continue
            for message in raw_messages:
                incoming = whatsapp_message_to_incoming_message(
                    message,
                    contact_names=contact_names,
                )
                if incoming:
                    messages.append(incoming)

    return messages


def whatsapp_message_to_incoming_message(
    message: dict,
    *,
    contact_names: dict[str, str],
) -> IncomingMessage | None:
    if not isinstance(message, dict):
        return None

    from_id = message_identity(message, "from")
    message_id = message.get("id")
    if from_id is None or message_id is None:
        logger.warning("Skipping WhatsApp message: missing or invalid sender/message identity")
        return None

    text = message.get("text")
    if not isinstance(text, dict):
        return None

    body = text.get("body")
    if not isinstance(body, str) or not body.strip():
        return None

    external_id = str(from_id)
    return IncomingMessage(
        event_id=f"whatsapp:{message_id}",
        channel="whatsapp",
        external_chat_id=external_id,
        external_user_id=external_id,
        sender_name=contact_names.get(external_id),
        text=body,
    )


def whatsapp_contact_names_by_id(value: dict) -> dict[str, str]:
    names: dict[str, str] = {}
    contacts = value.get("contacts")
    if not isinstance(contacts, list):
        return names
    for contact in contacts:
        if not isinstance(contact, dict):
            continue

        profile = contact.get("profile")
        if not isinstance(profile, dict):
            continue

        name = profile.get("name")
        if isinstance(name, str) and name.strip():
            for key in ("wa_id", "user_id", "parent_user_id"):
                if identity := whatsapp_identity(contact.get(key)):
                    names[identity] = name.strip()

    return names


def whatsapp_reply_text(reply: ServiceReply) -> str:
    return reply.answer


def read_optional_text(path: str) -> str | None:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def decode_secret_value(data: dict, key: str) -> str | None:
    value = data.get(key)
    if not isinstance(value, str):
        return None
    try:
        decoded = base64.b64decode(value).decode("utf-8").strip()
    except Exception:
        return None
    return decoded or None
