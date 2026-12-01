"""Teams Graph API integration — 1:1 chat creation and messaging.

All HTTP calls use ``httpx.AsyncClient`` with proper auth headers.
Errors are mapped to the typed hierarchy in ``entrabot.errors``.

Supports two identity modes:
  - **Agent User** (three-hop flow): messages sent as 'EntraBot Agent'
  - **Delegated** (MSAL): messages sent as the human, prefixed [EntraBot]
"""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from entrabot.auth.certificate import build_client_assertion
from entrabot.config import EntraBotConfig
from entrabot.errors import (
    AgentIDNotAvailable,
    ChatNotFound,
    ExpiredSponsorChannelError,
    MessageTooLong,
    NoActiveSponsorChannelError,
    RateLimitError,
    RequesterNotInChatError,
    RequesterNotSponsorError,
    SponsorChannelMismatchError,
    TeamsNotLicensed,
    TokenExchangeError,
    TokenExpiredError,
)
from entrabot.graph_helpers import odata_escape
from entrabot.platform import get_credential_store
from entrabot.tools.audit import log_event
from entrabot.tools.rate_limit import (
    RetryOn429Transport,
    parse_retry_after,
    proxied_async_transport,
)
from entrabot.tools.reactions import (
    CUSTOM_REACTION,
    MessageReaction,
    canonical_timestamp,
    parse_reactions,
)
from entrabot.url_safety import _is_graph_url

logger = logging.getLogger("entrabot.tools.teams")

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
TOKEN_ENDPOINT = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"

GRAPH_RESOURCE_SCOPE = "https://graph.microsoft.com/.default"
STORAGE_RESOURCE_SCOPE = "https://storage.azure.com/.default"

MAX_MESSAGE_LENGTH = 28_000


def _token_url(tenant_id: str) -> str:
    return TOKEN_ENDPOINT.format(tenant=tenant_id)


# Certificates whose approaching expiry has already been logged by this process.
_expiry_warned: set[str] = set()


def _build_windows_cng_assertion(config: EntraBotConfig, token_endpoint: str) -> str:
    """Hop-1 assertion signed by the non-exportable CNG key behind ``blueprint_cert_sha1``.

    Credential Manager is never consulted: the key isn't there, and it can't even be
    reached from an SSH or scheduled-task logon session.

    A certificate that is missing, expired, or has no key here is reported as what it
    is, with what to do, instead of as Entra's ``invalid_client``. The check is one
    local certificate-store read; a failure to perform it never blocks signing.
    """
    from entrabot.auth.cncrypt_signer import SigningError
    from entrabot.platform import wincert

    sha1 = config.blueprint_cert_sha1 or ""
    try:
        health = wincert.cert_health(sha1)
    except Exception as exc:  # noqa: BLE001 — advisory; signing reports the real failure
        logger.debug("Blueprint certificate health check skipped: %s", exc)
        health = None

    if health is not None:
        if not health.usable:
            raise AgentIDNotAvailable(health.message)
        if health.status == "expiring" and sha1 not in _expiry_warned:
            _expiry_warned.add(sha1)
            logger.warning("%s", health.message)

    try:
        return build_client_assertion(
            cert_thumbprint=config.blueprint_cert_thumbprint,
            cert_sha1=sha1,
            client_id=config.blueprint_app_id,
            token_endpoint=token_endpoint,
        )
    except SigningError as exc:
        raise AgentIDNotAvailable(
            f"The Blueprint certificate could not sign the Hop 1 assertion: {exc}"
        ) from exc


def _build_keystore_assertion(config: EntraBotConfig, token_endpoint: str) -> str:
    """Hop-1 assertion on macOS and Linux, signed by the key stored with the certificate
    ``blueprint_cert_sha1`` names (``entrabot.platform.keycert``).

    That keystore item is this agent's own. The account's older single key
    (``entrabot`` / ``blueprint-private-key``) is not read here, even when this agent's item
    is missing: it may be another agent's, and Entra would answer ``invalid_client`` for a
    reason nobody could see. A keystore that can't be read stops the sign-in (fail closed).
    """
    from entrabot.platform import keycert

    sha1 = config.blueprint_cert_sha1 or ""
    try:
        health = keycert.cert_health(sha1)
        private_key_pem = keycert.load_private_key_pem(sha1) if health.usable else None
    except keycert.CertStoreError as exc:
        raise AgentIDNotAvailable(str(exc)) from exc
    if not health.usable:
        raise AgentIDNotAvailable(health.message)
    if health.status == "expiring" and sha1 not in _expiry_warned:
        _expiry_warned.add(sha1)
        logger.warning("%s", health.message)
    if not private_key_pem:
        raise AgentIDNotAvailable(
            "The Blueprint certificate's private key is not stored with it. "
            "Run ./scripts/setup.sh to create and register a new certificate."
        )
    return build_client_assertion(
        private_key_pem=private_key_pem,
        cert_thumbprint=config.blueprint_cert_thumbprint,
        client_id=config.blueprint_app_id,
        token_endpoint=token_endpoint,
    )


def _build_blueprint_assertion(config: EntraBotConfig, token_endpoint: str) -> str:
    """Build the Hop-1 client assertion.

    A contained server whose launcher holds the certificate key (macOS, Seatbelt) asks the
    launcher for it and never reads the key store: see :mod:`entrabot.sandbox.signer`.
    """
    from entrabot.sandbox import signer

    if signer.available():
        try:
            return signer.assertion()
        except signer.SignerError as exc:
            raise AgentIDNotAvailable(str(exc)) from exc
    return _build_local_blueprint_assertion(config, token_endpoint)


def _build_local_blueprint_assertion(config: EntraBotConfig, token_endpoint: str) -> str:
    """Build the Hop-1 client assertion with the key in this computer's key store.

    With ``blueprint_cert_sha1`` configured (every setup the wizard has made) the certificate
    it names decides: on Windows the non-exportable CNG key behind it signs, and the
    credential store is never read; on macOS and Linux the key stored with it in the OS
    keystore signs.

    Without it, the account's single keystore PEM is used: a macOS or Linux setup from before
    the wizard, and any platform whose setup wrote a PEM into keyring (most test fixtures).
    """
    if sys.platform == "win32" and config.blueprint_cert_sha1:
        return _build_windows_cng_assertion(config, token_endpoint)
    if sys.platform != "win32" and config.blueprint_cert_sha1:
        return _build_keystore_assertion(config, token_endpoint)

    try:
        store = get_credential_store()
        private_key_pem = store.retrieve("entrabot", "blueprint-private-key")
    except Exception:
        if sys.platform != "win32":
            raise
        # Credential Manager is unreachable (SSH and scheduled-task sessions have no
        # credential set). Windows doesn't keep the key there anyway.
        private_key_pem = None
    if private_key_pem:
        return build_client_assertion(
            private_key_pem=private_key_pem,
            cert_thumbprint=config.blueprint_cert_thumbprint,
            client_id=config.blueprint_app_id,
            token_endpoint=token_endpoint,
        )

    if sys.platform == "win32":
        raise AgentIDNotAvailable(
            "ENTRABOT_BLUEPRINT_CERT_SHA1 missing. "
            "Run scripts\\setup-windows.cmd to generate the Blueprint cert."
        )

    raise AgentIDNotAvailable(
        "Blueprint private key not found in credential store. "
        "Run ./scripts/setup.sh to generate and store the certificate."
    )


def _parse_token_response(resp: httpx.Response, hop: str) -> dict[str, Any]:
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise TokenExchangeError(
            hop=hop,
            error="non_json_response",
            description=f"HTTP {resp.status_code}: {resp.text[:200]}",
        ) from exc


def _check_token_response(hop: str, data: dict[str, Any]) -> str:
    """Extract access_token from a token response, raising on error."""
    if "error" in data:
        raise TokenExchangeError(
            hop=hop,
            error=data["error"],
            description=data.get("error_description", "unknown"),
        )
    token = data.get("access_token")
    if not token:
        raise TokenExchangeError(
            hop=hop,
            error="missing_token",
            description="Response did not contain access_token",
        )
    return token


def acquire_agent_user_token(
    config: EntraBotConfig,
    *,
    resource_scope: str = GRAPH_RESOURCE_SCOPE,
) -> str:
    """Acquire a delegated token for the Agent User via the three-hop flow.

    Hop 1: Blueprint → client_credentials → Blueprint token
    Hop 2: Agent Identity → FIC exchange (Blueprint token as assertion) → Agent Identity token
    Hop 3: Agent User → user_fic grant → delegated user token (idtyp=user)

    The resulting token can call any resource the Agent User has been
    consented for. *resource_scope* selects the resource at Hop 3 only —
    Hops 1+2 always exchange against ``api://AzureADTokenExchange/.default``
    (the FIC exchange scope). Defaults to Microsoft Graph; pass
    :data:`STORAGE_RESOURCE_SCOPE` for Azure Blob Storage (ADR-005).

    Raises ``AgentIDNotAvailable`` if config is incomplete,
    or ``TokenExchangeError`` if any hop fails.
    """
    if not all(
        [
            config.blueprint_app_id,
            config.blueprint_cert_thumbprint,
            config.tenant_id,
            config.agent_id,
            config.agent_user_id,
        ]
    ):
        raise AgentIDNotAvailable(
            "Agent User credentials not configured. Run ./scripts/setup.sh first."
        )

    url = _token_url(config.tenant_id)  # type: ignore[arg-type]

    timeout = httpx.Timeout(15.0)

    jwt_assertion = _build_blueprint_assertion(config, url)

    # Hop 1: Blueprint exchange token (T1) via client_credentials
    # The Blueprint authenticates with a certificate assertion and requests a token
    # scoped for Agent Identity impersonation (fmi_path=AgentIdentity).
    with httpx.Client(timeout=timeout) as client:
        hop1_resp = client.post(
            url,
            data={
                "client_id": config.blueprint_app_id,
                "scope": "api://AzureADTokenExchange/.default",
                "fmi_path": config.agent_id,
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": jwt_assertion,
            },
        )
    hop1 = "hop1:blueprint"
    t1_token = _check_token_response(hop1, _parse_token_response(hop1_resp, hop1))

    # Hop 2: Agent Identity exchange token (T2)
    # The Agent Identity presents T1 as its client assertion.
    # Entra validates T1.aud == Agent Identity's parent (Blueprint).
    with httpx.Client(timeout=timeout) as client:
        hop2_resp = client.post(
            url,
            data={
                "client_id": config.agent_id,
                "scope": "api://AzureADTokenExchange/.default",
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": t1_token,
            },
        )
    hop2 = "hop2:agent_identity"
    t2_token = _check_token_response(hop2, _parse_token_response(hop2_resp, hop2))

    # Hop 3: Agent User resource token via user_fic grant
    # Presents both T1 (client_assertion) and T2 (user_federated_identity_credential).
    # Entra validates T2.aud == Agent Identity, then issues a delegated token
    # with idtyp=user for the Agent User scoped for *resource_scope*.
    with httpx.Client(timeout=timeout) as client:
        hop3_resp = client.post(
            url,
            data={
                "client_id": config.agent_id,
                "scope": resource_scope,
                "grant_type": "user_fic",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": t1_token,
                "user_id": config.agent_user_id,
                "user_federated_identity_credential": t2_token,
                "requested_token_use": "on_behalf_of",
            },
        )
    hop3 = "hop3:agent_user"
    resource_token = _check_token_response(hop3, _parse_token_response(hop3_resp, hop3))

    return resource_token


# Storage-token cache (#128). Every blob operation asks for a token; without a
# cache each one ran the full three-hop flow (~1-2s). Keyed by agent identity so
# a config change never reuses another identity's token.
STORAGE_TOKEN_REFRESH_MARGIN = 5 * 60  # refetch this many seconds before ``exp``
STORAGE_TOKEN_FALLBACK_TTL = 55 * 60  # lifetime assumed when ``exp`` is unreadable
_storage_token_lock = threading.Lock()
_storage_token_cache: dict[tuple[str | None, ...], tuple[str, float]] = {}


def _storage_token_key(config: EntraBotConfig) -> tuple[str | None, ...]:
    return (config.tenant_id, config.agent_id, config.agent_user_id)


def _token_expiry(token: str) -> float:
    """Return the JWT ``exp`` claim, or a conservative fallback.

    The token was just issued to us by Entra over TLS, so the payload is read
    without signature validation — it only sets the cache lifetime. A wrong
    guess is corrected by the blob 401 → invalidate → retry path.
    """
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return time.time() + STORAGE_TOKEN_FALLBACK_TTL


def acquire_agent_user_storage_token(config: EntraBotConfig) -> str:
    """Three-hop variant for Azure Blob Storage (ADR-005), cached.

    Same first two hops as :func:`acquire_agent_user_token`; Hop 3 swaps
    the resource scope from Graph to ``https://storage.azure.com/.default``.
    Requires the Agent Identity to have been consented for Storage during
    ``setup.sh``.

    The token is reused until :data:`STORAGE_TOKEN_REFRESH_MARGIN` before its
    ``exp``. The lock is held across the fetch so concurrent cold callers (boot
    resolves cursors in parallel) share one three-hop exchange. Failures are
    not cached.
    """
    key = _storage_token_key(config)
    with _storage_token_lock:
        cached = _storage_token_cache.get(key)
        if cached is not None and time.time() < cached[1] - STORAGE_TOKEN_REFRESH_MARGIN:
            return cached[0]
        token = acquire_agent_user_token(config, resource_scope=STORAGE_RESOURCE_SCOPE)
        _storage_token_cache[key] = (token, _token_expiry(token))
        return token


def invalidate_agent_user_storage_token(
    config: EntraBotConfig, *, rejected_token: str | None = None
) -> None:
    """Drop the cached storage token so the next call re-runs the three-hop flow.

    With ``rejected_token``, evict only if the cache still holds that token: a
    late 401 for an already-replaced token must not discard the fresh one that
    concurrent requests are sharing.
    """
    key = _storage_token_key(config)
    with _storage_token_lock:
        cached = _storage_token_cache.get(key)
        if cached is None:
            return
        if rejected_token is not None and cached[0] != rejected_token:
            return
        del _storage_token_cache[key]


def clear_storage_token_cache() -> None:
    """Drop every cached storage token (test isolation)."""
    with _storage_token_lock:
        _storage_token_cache.clear()


def acquire_agent_identity_token(
    config: EntraBotConfig,
    *,
    resource_scope: str = GRAPH_RESOURCE_SCOPE,
) -> str:
    """Acquire an app-only token as the Agent Identity via the Blueprint FIC.

    Two hops only — stops at the Agent Identity (no user_fic grant). Used
    by :mod:`entrabot.identity.sponsors` to read the Agent Identity's
    Graph sponsors relationship, which requires app-only auth.
    """
    if not all(
        [
            config.blueprint_app_id,
            config.blueprint_cert_thumbprint,
            config.tenant_id,
            config.agent_id,
        ]
    ):
        raise AgentIDNotAvailable(
            "Agent Identity credentials not configured. Run ./scripts/setup.sh first."
        )

    url = _token_url(config.tenant_id)  # type: ignore[arg-type]
    timeout = httpx.Timeout(15.0)

    jwt_assertion = _build_blueprint_assertion(config, url)

    with httpx.Client(timeout=timeout) as client:
        hop1_resp = client.post(
            url,
            data={
                "client_id": config.blueprint_app_id,
                "scope": "api://AzureADTokenExchange/.default",
                "fmi_path": config.agent_id,
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": jwt_assertion,
            },
        )
    hop1 = "hop1:blueprint"
    t1_token = _check_token_response(hop1, _parse_token_response(hop1_resp, hop1))

    with httpx.Client(timeout=timeout) as client:
        hop2_resp = client.post(
            url,
            data={
                "client_id": config.agent_id,
                "scope": resource_scope,
                "grant_type": "client_credentials",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": t1_token,
            },
        )
    hop2 = "hop2:agent_identity"
    return _check_token_response(hop2, _parse_token_response(hop2_resp, hop2))


async def create_one_on_one_chat(
    *,
    token: str,
    target_email: str,
    target_tenant_id: str | None = None,
    agent_user_id: str | None = None,
) -> dict:
    """Create a 1:1 chat between the Agent User and a target user by email.

    Graph ``POST /chats`` with ``chatType: "oneOnOne"`` is idempotent —
    calling it twice with the same pair returns the existing chat.

    For cross-tenant users, provide ``target_tenant_id`` (their home tenant
    GUID) so Graph resolves the identity correctly.

    Returns dict with ``chat_id`` and ``created_at``.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    target_member: dict = {
        "@odata.type": "#microsoft.graph.aadUserConversationMember",
        "roles": ["owner"],
        "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(target_email)}')",
    }
    if target_tenant_id:
        target_member["tenantId"] = target_tenant_id

    # Agent User must be listed with their object ID — /me is not valid
    # in user@odata.bind. If not provided, resolve via /me endpoint.
    if not agent_user_id:
        transport_me = RetryOn429Transport(wrapped=proxied_async_transport())
        async with httpx.AsyncClient(transport=transport_me) as me_client:
            me_resp = await me_client.get(
                f"{GRAPH_BASE}/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            if me_resp.status_code == 200:
                agent_user_id = me_resp.json().get("id", "")

    _agent_bind_value = odata_escape(agent_user_id or "")
    agent_member: dict = {
        "@odata.type": "#microsoft.graph.aadUserConversationMember",
        "roles": ["owner"],
        "user@odata.bind": (f"https://graph.microsoft.com/v1.0/users('{_agent_bind_value}')"),
    }

    payload = {
        "chatType": "oneOnOne",
        "members": [agent_member, target_member],
    }

    logger.info("Creating 1:1 chat with %s", target_email)

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/chats",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 403:
            raise TeamsNotLicensed(
                "Agent User does not have a Teams license. "
                "Assign E3/E5/Teams Enterprise to the Agent User."
            )
        if resp.status_code == 401:
            raise TokenExpiredError("Agent User token expired — re-acquire via three-hop flow")
        if resp.status_code == 400:
            try:
                error_body = resp.json()
                error_msg = error_body.get("error", {}).get("message", resp.text)
            except Exception:
                error_msg = resp.text or "Bad Request"
            logger.error("400 creating 1:1 chat: %s", error_msg)
            raise ValueError(f"Graph API rejected chat creation: {error_msg}")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()

        chat = resp.json()
        chat_id = chat["id"]
        logger.info("1:1 chat established: %s with %s", chat_id, target_email)
        return {
            "chat_id": chat_id,
            "created_at": chat.get("createdDateTime"),
        }


async def create_or_find_chat(
    *,
    token: str,
    human_user_ids: list[str],
    agent_user_id: str | None = None,
    human_user_tenant_ids: list[str] | None = None,
    human_user_mails: list[str] | None = None,
    human_user_types: list[str] | None = None,
) -> dict:
    """Create or resume a Teams chat between the Agent User and human(s).

    If a single human user is provided, creates a ``oneOnOne`` chat
    (idempotent) — this includes a lone B2B guest. If multiple humans are
    provided, creates a ``group`` chat with a topic.

    For B2B guest users (``human_user_types`` contains ``"Guest"``), the
    member is bound by email + home tenant ID rather than object ID, matching
    Graph API Create chat Example 7. The guest member's role is ``"owner"``,
    same as any other member.

    For external/federated users, ``human_user_tenant_ids`` provides the home
    tenant GUID (parallel to ``human_user_ids``).  When a tenant ID is
    present the member payload includes ``tenantId`` and the
    ``user@odata.bind`` references the user's email (from
    ``human_user_mails``) so Graph can route the chat cross-tenant
    (see Graph API Create chat — Example 7).
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    tenant_ids = human_user_tenant_ids or [""] * len(human_user_ids)
    mails = human_user_mails or [""] * len(human_user_ids)
    user_types = human_user_types or [""] * len(human_user_ids)

    members: list[dict] = []
    for i, uid in enumerate(human_user_ids):
        tid = tenant_ids[i] if i < len(tenant_ids) else ""
        mail = mails[i] if i < len(mails) else ""
        utype = user_types[i] if i < len(user_types) else ""

        is_guest = utype.lower() == "guest" if utype and utype.lower() != "none" else False

        if is_guest and tid and mail:
            # Example 7: B2B guest → federated via home tenant.
            # Uses the user's email + home tenantId so Graph resolves
            # their real identity (not the guest object, which is invisible
            # to Teams).  Role must be "owner" per the docs.
            member: dict = {
                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                "roles": ["owner"],
                "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(mail)}')",
                "tenantId": tid,
            }
        elif tid:
            # Example 7: Non-guest federated user — email + tenantId
            user_ref = mail if mail else uid
            member = {
                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                "roles": ["owner"],
                "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(user_ref)}')",
                "tenantId": tid,
            }
        else:
            # In-tenant member — use object ID, role="owner"
            member = {
                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                "roles": ["owner"],
                "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(uid)}')",
            }
        members.append(member)

    # Add Agent User as explicit member if ID is provided
    if agent_user_id:
        members.insert(
            0,
            {
                "@odata.type": "#microsoft.graph.aadUserConversationMember",
                "roles": ["owner"],
                "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(agent_user_id)}')",
            },
        )

    is_group = len(human_user_ids) > 1
    chat_payload: dict = {
        "chatType": "group" if is_group else "oneOnOne",
        "members": members,
    }
    if is_group:
        chat_payload["topic"] = "EntraBot Agent Chat"

    logger.info("Creating chat — payload: %s", chat_payload)

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/chats",
            json=chat_payload,
            headers=headers,
        )
        if resp.status_code == 403:
            raise TeamsNotLicensed(
                "Agent User does not have a Teams license. "
                "Assign E3/E5/Teams Enterprise to the Agent User."
            )
        if resp.status_code == 401:
            raise TokenExpiredError("Agent User token expired — re-acquire via three-hop flow")
        if resp.status_code == 404:
            error_body = resp.json().get("error", {})
            error_msg = error_body.get("message", resp.text)
            raise ChatNotFound(
                f"Chat creation failed (404): {error_msg}. "
                "This usually means a federated user's email doesn't match "
                "their actual UPN. Check ENTRABOT_HUMAN_USER_MAILS in .env."
            )
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()

        chat = resp.json()
        chat_id = chat["id"]
        logger.info("Teams chat established: %s (type=%s)", chat_id, chat.get("chatType"))

        # Verify chat members were added correctly
        try:
            verify_resp = await client.get(
                f"{GRAPH_BASE}/chats/{chat_id}/members",
                headers={"Authorization": f"Bearer {token}"},
            )
            if verify_resp.status_code == 200:
                actual_members = verify_resp.json().get("value", [])
                for m in actual_members:
                    display = m.get("displayName", "?")
                    roles = m.get("roles", [])
                    tid = m.get("tenantId", "")
                    logger.info(
                        "  Chat member: %s (roles=%s, tenantId=%s)",
                        display,
                        roles,
                        tid,
                    )
            else:
                logger.warning("Could not verify chat members: HTTP %d", verify_resp.status_code)
        except Exception:
            logger.warning("Chat member verification failed", exc_info=True)

        return {
            "chat_id": chat_id,
            "created_at": chat.get("createdDateTime"),
        }


async def _get_sponsor_records() -> list:
    """Fetch Agent Identity sponsor records (defers to the files-tool helper).

    Centralized in ``tools.files`` so the same enrichment + chat-members
    email-fallback logic is shared between the file-share gate and the
    Teams add-member gate. Re-exported here so tests can patch the
    symbol at ``entrabot.tools.teams._get_sponsor_records``.
    """
    from entrabot.tools.files import _get_sponsor_records as _files_get_sponsors

    return await _files_get_sponsors()


async def _fetch_chat_members_for_gate(chat_id: str) -> list[dict]:
    """Fetch chat members for the sponsor-membership gate (sync helper, thread-offloaded).

    Wraps ``identity.sponsors.fetch_chat_members`` so tests can patch
    this single attribute on ``entrabot.tools.teams`` and so the live
    code path doesn't hit Graph from inside ``add_member`` synchronously.
    """
    import asyncio

    from entrabot.config import get_config
    from entrabot.identity.sponsors import fetch_chat_members

    return await asyncio.to_thread(fetch_chat_members, get_config(), chat_id)


async def add_member(
    *,
    chat_id: str,
    token: str,
    email: str,
    requester_email: str,
    tenant_id: str | None = None,
) -> dict:
    """Add a user to an existing Teams chat. Sponsor-gated.

    Authorization model (mirrors ``share_file`` 2026-04-30 inverted
    gate): only Agent Identity sponsors are authorized to direct the
    agent to invite anyone into a Teams chat. A sponsor may invite
    anyone they choose — the invitee (``email``) is not checked against
    the allowlist. Two gates run before the Graph mutation:

    1. **Requester is a sponsor.** ``requester_email`` must match an
       Agent Identity sponsor record (any email identifier form).
    2. **Requester is a member of ``chat_id``.** Their ``user_id`` must
       appear in the chat's member list — defends against an LLM
       fabricating a sponsor email that doesn't match the actual
       conversation context.

    ``audit_log`` (via ``log_event``) fires BEFORE the Graph call so a
    blocked add still produces a record.

    For external/federated invitees, provide ``tenant_id`` (their home
    tenant GUID); Graph resolves the email cross-tenant via Example 7.
    For in-tenant invitees, omit ``tenant_id``.

    Args:
        chat_id: Teams chat ID to invite into. Required.
        token: Agent User access token for Graph.
        email: Invitee email address (sponsors may invite anyone).
        requester_email: Email of the human (sponsor) who asked the
            agent to invite. Required. Derived from the active
            conversation context — never the agent's own address.
        tenant_id: Optional home tenant GUID for federated invitees.

    Raises:
        ValueError: ``requester_email`` or ``chat_id`` missing.
        RequesterNotSponsorError: ``requester_email`` not in sponsor allowlist.
        RequesterNotInChatError: requester is a sponsor but not a member of ``chat_id``.
    """
    if not requester_email:
        raise ValueError("requester_email is required")
    if not chat_id:
        raise ValueError("chat_id is required")

    audit_resource = f"chats/{chat_id}/members"
    audit_metadata = {
        "requester_email": requester_email,
        "chat_id": chat_id,
        "invitee_email": email,
        "tenant_id": tenant_id,
    }
    log_event(
        action="teams.add_member",
        resource=audit_resource,
        outcome="pending",
        metadata=audit_metadata,
    )

    try:
        # Gate 1: requester must be in the static sponsor allowlist.
        sponsors = await _get_sponsor_records()
        requester_lower = requester_email.strip().lower()
        matched_sponsor = next(
            (
                s
                for s in sponsors
                if any(e.lower() == requester_lower for e in s.email_identifiers())
            ),
            None,
        )
        if matched_sponsor is None or not matched_sponsor.user_id:
            err = RequesterNotSponsorError(requester=requester_email)
            log_event(
                action="teams.add_member",
                resource=audit_resource,
                outcome="failure",
                metadata={
                    **audit_metadata,
                    "supplied_chat_id": chat_id,
                    "bound_chat_id": "",
                    "error": type(err).__name__,
                    "message": str(err),
                },
            )
            raise err

        # Gate 3 (authorization fix): matched sponsor must be actively engaged in the
        # cited chat — i.e., the server must have successfully pushed a recent
        # (within TTL) inbound message from this sponsor in this chat. Defends
        # the Chain A confused-deputy: an attacker in chat A cannot get the
        # agent to mutate chat B even when the sponsor is a genuine member of
        # B. See engineering-history/research/hard-won-learnings.md Learning #67 and
        # src/entrabot/identity/active_channel.py.
        from entrabot.identity.active_channel import get_bindings

        binding = get_bindings().lookup(matched_sponsor.user_id)
        bound_chat_id = binding.chat_id if binding is not None else ""

        if binding is None:
            err = NoActiveSponsorChannelError(
                sponsor_user_id=matched_sponsor.user_id,
                chat_id=chat_id,
            )
            log_event(
                action="teams.add_member",
                resource=audit_resource,
                outcome="failure",
                metadata={
                    **audit_metadata,
                    "supplied_chat_id": chat_id,
                    "bound_chat_id": "",
                    "error": type(err).__name__,
                    "message": str(err),
                },
            )
            raise err

        if binding.chat_id != chat_id:
            err = SponsorChannelMismatchError(
                sponsor_user_id=matched_sponsor.user_id,
                supplied_chat_id=chat_id,
                bound_chat_id=binding.chat_id,
            )
            log_event(
                action="teams.add_member",
                resource=audit_resource,
                outcome="failure",
                metadata={
                    **audit_metadata,
                    "supplied_chat_id": chat_id,
                    "bound_chat_id": binding.chat_id,
                    "error": type(err).__name__,
                    "message": str(err),
                },
            )
            raise err

        # Gate 2 (defense-in-depth): existing Graph membership check.
        members = await _fetch_chat_members_for_gate(chat_id)
        matched_user_id = matched_sponsor.user_id.lower()
        if not any((m.get("user_id") or "").strip().lower() == matched_user_id for m in members):
            err = RequesterNotInChatError(requester=requester_email, chat_id=chat_id)
            log_event(
                action="teams.add_member",
                resource=audit_resource,
                outcome="failure",
                metadata={
                    **audit_metadata,
                    "supplied_chat_id": chat_id,
                    "bound_chat_id": bound_chat_id,
                    "error": type(err).__name__,
                    "message": str(err),
                },
            )
            raise err
    except (
        RequesterNotSponsorError,
        RequesterNotInChatError,
        NoActiveSponsorChannelError,
        SponsorChannelMismatchError,
        ExpiredSponsorChannelError,
    ):
        raise

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    member_payload: dict = {
        "@odata.type": "#microsoft.graph.aadUserConversationMember",
        "roles": ["owner"],
        "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{odata_escape(email)}')",
    }
    if tenant_id:
        member_payload["tenantId"] = tenant_id

    logger.info("Adding member to chat %s: %s (tenant=%s)", chat_id, email, tenant_id)

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    try:
        async with httpx.AsyncClient(transport=transport) as client:
            resp = await client.post(
                f"{GRAPH_BASE}/chats/{chat_id}/members",
                json=member_payload,
                headers=headers,
            )
            if resp.status_code == 404:
                try:
                    error_body = resp.json().get("error", {})
                    error_msg = error_body.get("message", resp.text)
                except Exception:
                    error_msg = resp.text or "Not found"
                raise ChatNotFound(f"Could not add member: {error_msg}")
            if resp.status_code == 401:
                raise TokenExpiredError("Agent User token expired — re-acquire via three-hop flow")
            if resp.status_code == 429:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
                raise RateLimitError(retry_after)
            resp.raise_for_status()

            # POST /members may return 201 with empty body
            if resp.text.strip():
                result = resp.json()
                display_name = result.get("displayName", email)
            else:
                result = {}
                display_name = email
            logger.info("Member added: %s", display_name)
    except Exception as exc:
        log_event(
            action="teams.add_member",
            resource=audit_resource,
            outcome="failure",
            metadata={
                **audit_metadata,
                "supplied_chat_id": chat_id,
                "bound_chat_id": bound_chat_id,
                "error": type(exc).__name__,
                "message": str(exc),
            },
        )
        raise

    log_event(
        action="teams.add_member",
        resource=audit_resource,
        outcome="success",
        metadata={
            **audit_metadata,
            "supplied_chat_id": chat_id,
            "bound_chat_id": bound_chat_id,
            "member_id": result.get("id", ""),
            "display_name": display_name,
        },
    )
    return {
        "member_id": result.get("id", ""),
        "display_name": display_name,
        "roles": result.get("roles", ["owner"]),
    }


async def list_members(
    *,
    chat_id: str,
    token: str,
) -> list[dict]:
    """List members of a Teams chat with their user IDs.

    Returns a list of dicts with user_id, name, and email — useful for
    resolving @mention targets.
    """
    headers = {"Authorization": f"Bearer {token}"}

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/chats/{chat_id}/members",
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Agent User token expired — re-acquire via three-hop flow")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()

        members = resp.json().get("value", [])
        return [
            {
                "user_id": m.get("userId", ""),
                "name": m.get("displayName", ""),
                "email": m.get("email", ""),
                "roles": m.get("roles", []),
            }
            for m in members
        ]


async def send(
    *,
    chat_id: str,
    message: str,
    token: str,
    content_type: str = "html",
    mentions: list[dict] | None = None,
    prefix: str | None = None,
    attachments: list[dict] | None = None,
) -> dict:
    """Send *message* to the Teams chat identified by *chat_id*.

    ``content_type`` defaults to ``"html"`` per
    ``prompts/anatomy/channel-discipline.md`` ("Always HTML in
    Teams — no exceptions"). Pass ``content_type="text"`` explicitly
    only when plain text is genuinely required.

    When *prefix* is set (e.g. ``"[EntraBot]"``), the message is prefixed
    to indicate it was sent by the agent using delegated credentials.
    This is used in delegated mode where the message appears to come from
    the human's identity.

    ``mentions`` is an optional list of dicts with keys:
      - ``id``: int — matches the ``<at id="N">`` in the HTML body
      - ``name``: str — display name shown in the mention
      - ``user_id``: str — Entra user GUID of the mentioned user
    """
    if (not message or not message.strip()) and not attachments:
        raise ValueError("Message cannot be empty")

    # Apply prefix for delegated mode attribution
    if prefix:
        message = f"{prefix} {message}"

    if len(message) > MAX_MESSAGE_LENGTH:
        raise MessageTooLong(f"Message is {len(message)} chars, max is {MAX_MESSAGE_LENGTH}")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    payload: dict = {"body": {"contentType": content_type, "content": message}}
    if attachments:
        payload["attachments"] = attachments
    if mentions:
        payload["mentions"] = [
            {
                "id": int(m["id"]),
                "mentionText": m["name"],
                "mentioned": {
                    "user": {
                        "displayName": m["name"],
                        "id": m["user_id"],
                        "userIdentityType": "aadUser",
                    }
                },
            }
            for m in mentions
        ]

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/chats/{chat_id}/messages",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        if resp.status_code == 404:
            raise ChatNotFound(f"Chat {chat_id} not found")
        if resp.status_code == 400:
            try:
                error_body = resp.json()
                error_msg = error_body.get("error", {}).get("message", resp.text)
            except Exception:
                error_msg = resp.text or "Bad Request"
            logger.error("400 sending message: %s", error_msg)
            raise ValueError(f"Graph API rejected message: {error_msg}")
        resp.raise_for_status()

        msg = resp.json()
        logger.info("Message sent to chat %s: %s", chat_id, msg["id"])
        return {
            "message_id": msg["id"],
            "sent_at": msg.get("createdDateTime"),
        }


async def post_thinking_placeholder(
    chat_id: str,
    token: str,
    text: str = "thinking…",
) -> str:
    """Post a low-key HTML placeholder and return its message_id.

    Sent as italicized HTML so it reads as a working-indicator, not a
    substantive reply. Resolve via :func:`resolve_placeholder` when the
    real answer is ready.
    """
    payload = {
        "body": {
            "contentType": "html",
            "content": f"<i>{html.escape(text, quote=False)}</i>",
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/chats/{chat_id}/messages",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 404:
            raise ChatNotFound(f"Chat {chat_id} not found")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()

        msg_id: str = resp.json()["id"]
        logger.info("Posted thinking placeholder %s to chat %s", msg_id, chat_id)
        return msg_id


async def update_placeholder(
    chat_id: str,
    placeholder_id: str,
    progress_text: str,
    token: str,
) -> dict:
    """PATCH an existing placeholder with a short italic progress note.

    Pairs with :func:`post_thinking_placeholder` and
    :func:`resolve_placeholder` to implement the three-stage Teams
    pattern:

      1. ``post_thinking_placeholder`` — ack the human immediately.
      2. ``update_placeholder`` (zero or more) — surface progress so
         the human sees the agent working, not frozen.
      3. ``resolve_placeholder`` — commit the final answer (audit-logged).

    Unlike ``resolve_placeholder``, this is NOT a final commitment: no
    audit event, no fallback-to-new-message on Graph failure. A failed
    PATCH is logged and returned as ``mode="edit_failed"`` so the caller
    can see the degradation; the eventual ``resolve_placeholder`` call
    handles the real fallback. A spurious progress message appearing as
    a fresh chat ping would be worse UX than a stale placeholder.
    """
    payload = {
        "body": {
            "contentType": "html",
            "content": f"<i>{html.escape(progress_text, quote=False)}</i>",
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.patch(
            f"{GRAPH_BASE}/chats/{chat_id}/messages/{placeholder_id}",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        if 200 <= resp.status_code < 300:
            return {"message_id": placeholder_id, "mode": "edit"}

    logger.warning(
        "PATCH placeholder %s (progress update) failed (%d) — "
        "skipping, resolve_placeholder will retry",
        placeholder_id,
        resp.status_code,
    )
    return {"message_id": placeholder_id, "mode": "edit_failed"}


async def resolve_placeholder(
    chat_id: str,
    placeholder_id: str,
    final_message: str,
    token: str,
    *,
    content_type: str = "html",
    mentions: list[dict] | None = None,
    mode: str = "edit",
) -> dict:
    """Replace the placeholder with the final message.

    ``mode="edit"`` PATCHes the existing placeholder in place.
    ``mode="delete_repost"`` soft-deletes the placeholder and posts a
    fresh message so the chat pings again.

    If the underlying Graph call fails, falls back to posting the final
    message as a NEW message and returns ``mode="fallback_new"`` so the
    caller sees the degradation. Never leaves a stale placeholder with
    no final reply.
    """
    if mode not in ("edit", "delete_repost"):
        raise ValueError(f"invalid mode: {mode!r} (expected 'edit' or 'delete_repost')")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    transport = RetryOn429Transport(wrapped=proxied_async_transport())

    if mode == "edit":
        payload: dict = {
            "body": {"contentType": content_type, "content": final_message},
        }
        if mentions:
            payload["mentions"] = mentions
        async with httpx.AsyncClient(transport=transport) as client:
            resp = await client.patch(
                f"{GRAPH_BASE}/chats/{chat_id}/messages/{placeholder_id}",
                json=payload,
                headers=headers,
            )
            if resp.status_code == 401:
                raise TokenExpiredError("Token expired — re-acquire")
            if resp.status_code == 429:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
                raise RateLimitError(retry_after)
            if 200 <= resp.status_code < 300:
                return {"message_id": placeholder_id, "mode": "edit"}
            logger.warning(
                "PATCH placeholder %s failed (%d) — falling back to new message",
                placeholder_id,
                resp.status_code,
            )
        return await _post_fallback(chat_id, final_message, token, content_type, mentions)

    # delete_repost
    # Graph returns 405 on ``/chats/{id}/messages/{id}/softDelete`` — the
    # correct route for a delegated user token is the ``/me/`` alias, per
    # https://learn.microsoft.com/graph/api/chatmessage-softdelete.
    async with httpx.AsyncClient(transport=transport) as client:
        sd_resp = await client.post(
            f"{GRAPH_BASE}/me/chats/{chat_id}/messages/{placeholder_id}/softDelete",
            headers=headers,
        )
        if sd_resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if sd_resp.status_code == 429:
            retry_after = parse_retry_after(sd_resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        delete_ok = 200 <= sd_resp.status_code < 300
    if not delete_ok:
        logger.warning(
            "softDelete placeholder %s failed (%d) — posting final as new message",
            placeholder_id,
            sd_resp.status_code,
        )
        return await _post_fallback(chat_id, final_message, token, content_type, mentions)

    sent = await send(
        chat_id=chat_id,
        message=final_message,
        token=token,
        content_type=content_type,
        mentions=mentions,
    )
    return {"message_id": sent["message_id"], "mode": "delete_repost"}


async def _post_fallback(
    chat_id: str,
    final_message: str,
    token: str,
    content_type: str,
    mentions: list[dict] | None,
) -> dict:
    sent = await send(
        chat_id=chat_id,
        message=final_message,
        token=token,
        content_type=content_type,
        mentions=mentions,
    )
    return {"message_id": sent["message_id"], "mode": "fallback_new"}


async def delete_chat_message(
    chat_id: str,
    message_id: str,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Soft-delete a chat message the Agent User sent.

    Graph ``chatMessage: softDelete`` replaces the message body with a
    tombstone visible to chat participants; the message id is retained
    but the content is gone. Only the sender of the message can delete
    it via the delegated ``Chat.ReadWrite`` path (application permissions
    are NOT supported).

    URL shape: ``POST {GRAPH_BASE}/me/chats/{chat_id}/messages/{message_id}/softDelete``.
    The ``/me/`` alias is required — the ``/chats/{id}/...`` form returns
    405 Method Not Allowed.

    Returns:
        True on 2xx from Graph; False on other 4xx/5xx (e.g. 403 when
        trying to delete someone else's message, 404 for a missing
        message). The False path is logged for observability.

    Raises:
        TokenExpiredError on 401 so the caller can re-acquire.
        RateLimitError on 429 so the caller can honour Retry-After.
    """
    headers = {"Authorization": f"Bearer {token}"}

    owned_transport = transport or RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=owned_transport) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/me/chats/{chat_id}/messages/{message_id}/softDelete",
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        if 200 <= resp.status_code < 300:
            return True
        logger.warning(
            "softDelete chat message %s in chat %s failed: %d %s",
            message_id,
            chat_id,
            resp.status_code,
            resp.text[:200],
        )
        return False


# Longest a reaction call may take. Graph answers these in well under a second.
REACTION_TIMEOUT_SECONDS = 15.0

# Most reactions ``read`` lists for one message. The message's ``reaction_count`` says how
# many there are in all.
MAX_REACTIONS_LISTED = 20


@dataclass(frozen=True)
class ReactionCallResult:
    """How Graph answered a ``setReaction`` / ``unsetReaction`` call.

    ``status_code`` is reported as it came, so a caller can say what happened without
    guessing why.
    """

    ok: bool
    status_code: int


async def _post_reaction(
    action: str,
    *,
    chat_id: str,
    message_id: str,
    reaction_type: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ReactionCallResult:
    """POST ``setReaction`` or ``unsetReaction`` for one chat message.

    The IDs are percent-encoded as path segments. They come from tool arguments, and a slash
    or a question mark in one must not turn the call into a different Graph endpoint.

    Returns the outcome with Graph's status code: ``ok`` on 2xx (Graph answers 204), not ok
    on any other 4xx/5xx, which is logged.

    Raises:
        TokenExpiredError on 401 so the caller can re-acquire.
        RateLimitError on 429 so the caller can honour Retry-After.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = (
        f"{GRAPH_BASE}/chats/{quote(chat_id, safe=':@')}"
        f"/messages/{quote(message_id, safe='')}/{action}"
    )

    owned_transport = transport or RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(
        transport=owned_transport, timeout=REACTION_TIMEOUT_SECONDS
    ) as client:
        resp = await client.post(url, json={"reactionType": reaction_type}, headers=headers)
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        if 200 <= resp.status_code < 300:
            return ReactionCallResult(ok=True, status_code=resp.status_code)
        logger.warning(
            "%s on chat message %s in chat %s failed: %d %s",
            action,
            message_id,
            chat_id,
            resp.status_code,
            resp.text[:200],
        )
        return ReactionCallResult(ok=False, status_code=resp.status_code)


async def set_reaction(
    *,
    chat_id: str,
    message_id: str,
    reaction_type: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ReactionCallResult:
    """Add the caller's reaction to a chat message.

    Graph ``chatMessage: setReaction``, delegated ``Chat.ReadWrite`` or ``ChatMessage.Send``.
    *reaction_type* is one Unicode emoji; validate it with
    :func:`entrabot.tools.reactions.normalize_reaction_input` before calling. See
    :func:`_post_reaction` for the return value and what is raised.
    """
    return await _post_reaction(
        "setReaction",
        chat_id=chat_id,
        message_id=message_id,
        reaction_type=reaction_type,
        token=token,
        transport=transport,
    )


async def unset_reaction(
    *,
    chat_id: str,
    message_id: str,
    reaction_type: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ReactionCallResult:
    """Remove the caller's own reaction from a chat message.

    Graph ``chatMessage: unsetReaction``. It only ever removes the reaction of the identity
    the token belongs to. See :func:`_post_reaction` for the return value and what is raised.
    """
    return await _post_reaction(
        "unsetReaction",
        chat_id=chat_id,
        message_id=message_id,
        reaction_type=reaction_type,
        token=token,
        transport=transport,
    )


async def fetch_hosted_image(*, token: str, url: str) -> bytes | None:
    """Fetch an image from a Graph API hosted content URL.

    Only accepts URLs under ``graph.microsoft.com`` to prevent
    leaking the Bearer token to arbitrary hosts.

    Returns the raw image bytes on success, None on 404,
    raises TokenExpiredError on 401.
    """
    if not _is_graph_url(url):
        raise ValueError(f"URL is not a Graph API URL: {url}")

    headers = {"Authorization": f"Bearer {token}"}

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.get(url, headers=headers)
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 404:
            return None
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()
        return resp.content


# Teams chats (unlike channels) don't populate `replyToId` at the message
# level. When a user hits the "Reply" UI in a chat, Graph encodes the quote
# as an ``<attachment id="SOURCE_MESSAGE_ID"></attachment>`` tag embedded at
# the start of the body HTML. We parse those out into ``reply_to_ids`` so
# the agent can detect "is this a reply to one of my messages?" without
# additional Graph calls.
_REPLY_ATTACHMENT_RE = re.compile(
    r'<attachment\s+id=(?P<quote>["\'])(?P<id>[^"\']+)(?P=quote)[^>]*>',
    re.IGNORECASE,
)


def extract_reply_to_ids(body_content: str) -> list[str]:
    """Return message IDs referenced as Teams chat 'reply' quote-attachments.

    Returns an empty list if *body_content* has no ``<attachment id="...">``
    tags or is falsy. Deduplicates while preserving order.
    """
    if not body_content:
        return []
    seen: set[str] = set()
    ids: list[str] = []
    for m in _REPLY_ATTACHMENT_RE.finditer(body_content):
        msg_id = m.group("id")
        if msg_id and msg_id not in seen:
            seen.add(msg_id)
            ids.append(msg_id)
    return ids


async def fetch_chat_type(*, chat_id: str, token: str) -> str:
    """Look up a chat's ``chatType`` via Graph. Returns one of
    ``"oneOnOne"``, ``"group"``, ``"meeting"``, or ``""`` on any
    failure. Fail-open: never raises. Caller is responsible for
    caching — Graph rate limits apply.
    """
    if not chat_id or not token:
        return ""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{GRAPH_BASE}/chats/{chat_id}",
                headers={"Authorization": f"Bearer {token}"},
                params={"$select": "id,chatType"},
            )
            if resp.status_code != 200:
                return ""
            return str(resp.json().get("chatType") or "")
    except Exception:  # noqa: BLE001 - fail-open
        return ""


async def fetch_message(
    *,
    chat_id: str,
    message_id: str,
    token: str,
) -> dict | None:
    """Fetch a single chat message's body by ID. Fail-open.

    Used by the channel-push path to inline quoted context when a user
    hits the Teams "Reply" UI: :func:`extract_reply_to_ids` yields the
    source IDs, and we fetch each one to give the agent the original
    message without a tool round-trip.

    Returns the same shape as :func:`read` entries minus ``reply_to_ids``.
    Returns ``None`` on any 4xx/5xx — this is observability, not
    security; losing a quote fetch must not block the primary push.
    Caller should log a warning and proceed.

    Raises :class:`TokenExpiredError` on 401 so the standard refresh
    wrapper (``_with_token_retry``) can re-drive the call.
    """
    headers = {"Authorization": f"Bearer {token}"}

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/chats/{chat_id}/messages/{message_id}",
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Token expired — re-acquire")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        if not (200 <= resp.status_code < 300):
            return None

        m = resp.json()
        return {
            "message_id": m.get("id", message_id),
            "from": (m.get("from") or {}).get("user", {}).get("displayName", "unknown"),
            "content": (m.get("body") or {}).get("content", "") or "",
            "sent_at": m.get("createdDateTime"),
        }


class ChatMessages(list):
    """What :func:`read` returns: a list of message dicts, plus the reactions behind them.

    To everything that iterates, indexes or serializes it, this is the plain list ``read``
    always returned, holding only what a model may be shown. ``raw_reactions`` rides along
    for the poll's change detection: every reaction on every message as Graph returned it,
    keyed by message ID. It is not part of the list, so it is never serialized with it.
    """

    def __init__(
        self,
        messages: Iterable[dict] = (),
        raw_reactions: Mapping[str, list[MessageReaction]] | None = None,
    ) -> None:
        super().__init__(messages)
        self.raw_reactions: dict[str, list[MessageReaction]] = dict(raw_reactions or {})


async def read(
    *,
    chat_id: str,
    token: str,
    count: int = 5,
) -> ChatMessages:
    """Read recent messages from the human in the Teams chat.

    Returns up to *count* most recent messages, newest first. Each entry
    includes a ``reply_to_ids`` list — message IDs this message is an
    explicit quote-reply to (empty for regular chat messages) — and its
    reactions: ``reaction_count``, how many the message has, and
    ``reactions``, the newest :data:`MAX_REACTIONS_LISTED` of them as
    ``{reaction_type, display_name, user_id, created_at}``, newest first.
    ``display_name`` is empty unless the reaction is a custom one, whose
    name is free text and is wrapped like the body.

    The returned :class:`ChatMessages` also carries ``raw_reactions``: every
    reaction on every message as Graph returned it, keyed by message ID. The
    poll's change detection uses that, so it never depends on what a model is
    shown: not on the cap, and not on how a name is wrapped.
    """
    headers = {
        "Authorization": f"Bearer {token}",
    }

    transport = RetryOn429Transport(wrapped=proxied_async_transport())
    async with httpx.AsyncClient(transport=transport) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/chats/{chat_id}/messages",
            params={"$top": str(count), "$orderby": "createdDateTime desc"},
            headers=headers,
        )
        if resp.status_code == 401:
            raise TokenExpiredError("Agent User token expired — re-acquire via three-hop flow")
        if resp.status_code == 404:
            raise ChatNotFound(f"Chat {chat_id} not found")
        if resp.status_code == 429:
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), default=60)
            raise RateLimitError(retry_after)
        resp.raise_for_status()

        # Lazy import so the module boot cost of teams.py doesn't grow
        # for callers that never hit the wrap path (e.g. token-only).
        from entrabot.security.xpia import wrap_external

        messages = resp.json().get("value", [])
        out = ChatMessages()
        for m in messages:
            body_content = (m.get("body") or {}).get("content", "") or ""
            # Surface Graph's ``attachments`` array so downstream tools
            # (e.g. view_image) can resolve the hostedContents URL for
            # UUID-tagged inline images. The body HTML only contains
            # ``<attachment id="UUID">`` — the contentUrl lives here.
            raw_attachments = m.get("attachments") or []
            attachments = [
                {
                    "id": a.get("id"),
                    "content_type": a.get("contentType"),
                    "content_url": a.get("contentUrl"),
                    "name": a.get("name"),
                    "thumbnail_url": a.get("thumbnailUrl"),
                }
                for a in raw_attachments
            ]
            user_obj = (m.get("from") or {}).get("user", {}) or {}
            sender_id = str(user_obj.get("id") or "")
            # UPN is the canonical machine-identity field on Graph's message
            # payload; ``mail`` is a mailbox alias that some tenants populate
            # in its stead. Prefer UPN, fall back to mail, keep ``sender`` for
            # backwards-compat display alongside a first-class ``sender_upn``
            # so callers filter on identity, never on displayName.
            sender_email = user_obj.get("userPrincipalName") or user_obj.get("mail") or ""
            sender_upn = str(user_obj.get("userPrincipalName") or "")
            # Extract reply-to IDs from the RAW body (before wrapping) —
            # the ``<attachment id=...>`` markers are Graph metadata and
            # need to be visible to the extractor.
            reply_to_ids = extract_reply_to_ids(body_content)
            # XPIA envelope: wrap the model-facing body so the model
            # treats it as data. Metadata (message_id, sender_id, etc.)
            # stays outside the envelope so downstream filters/counts
            # still work. See src/entrabot/security/xpia.py.
            wrapped_body = wrap_external(
                body_content,
                source=f"teams:{chat_id}",
                sender=sender_email or sender_id or None,
                received_at=None,
            )
            # Reactions are external content too. The type is already reduced to one emoji,
            # a legacy name, "custom" or "unrecognized", none of which can carry text. A
            # custom reaction's name is whatever its creator typed, so it gets the envelope;
            # for anything else the name adds nothing and is left out. Only the newest few
            # are listed, so a much-reacted message doesn't swamp the read.
            all_reactions = parse_reactions(m.get("reactions"))
            out.raw_reactions[str(m["id"])] = all_reactions
            newest_first = sorted(
                all_reactions,
                key=lambda reaction: canonical_timestamp(reaction.created_at),
                reverse=True,
            )
            reactions = [
                {
                    "reaction_type": reaction.reaction_type,
                    "display_name": wrap_external(
                        reaction.display_name,
                        source=f"teams:{chat_id}",
                        sender=reaction.user_id or None,
                        received_at=None,
                    )
                    if reaction.reaction_type == CUSTOM_REACTION and reaction.display_name
                    else "",
                    "user_id": reaction.user_id,
                    "created_at": reaction.created_at,
                }
                for reaction in newest_first[:MAX_REACTIONS_LISTED]
            ]
            out.append(
                {
                    "message_id": m["id"],
                    "from": user_obj.get("displayName", "unknown"),
                    "sender": str(sender_email or ""),
                    "sender_id": sender_id,
                    "sender_upn": sender_upn,
                    "content": wrapped_body,
                    "content_text": wrapped_body,
                    "sent_at": m.get("createdDateTime"),
                    "reply_to_ids": reply_to_ids,
                    "attachments": attachments,
                    "reactions": reactions,
                    "reaction_count": len(all_reactions),
                }
            )
        return out


def is_agent_message(
    message: dict,
    *,
    agent_upn: str | None,
    agent_object_id: str | None,
) -> bool:
    """True if *message* was sent by the agent itself.

    Matches ``sender_upn`` (case-insensitive) against *agent_upn* first, then ``sender_id``
    against *agent_object_id*. Never the display name, which anyone can change (Learning #69).
    """
    agent_upn_normalized = (agent_upn or "").strip().lower() or None
    agent_oid_normalized = (agent_object_id or "").strip() or None
    msg_upn = str(message.get("sender_upn") or "").strip().lower()
    msg_oid = str(message.get("sender_id") or "").strip()
    upn_match = bool(agent_upn_normalized and msg_upn and msg_upn == agent_upn_normalized)
    oid_match = bool(agent_oid_normalized and msg_oid and msg_oid == agent_oid_normalized)
    return upn_match or oid_match


def filter_human_messages(
    messages: list[dict],
    *,
    agent_upn: str | None = None,
    agent_object_id: str | None = None,
    sent_message_ids: set[str] | None = None,
) -> list[dict]:
    """Return only messages from the human (not the agent, not system messages).

    Identity match order — display name is NEVER an identity predicate:

    1. ``sender_upn`` (case-insensitive) vs *agent_upn* (canonical).
    2. ``sender_id`` (AAD object-id) vs *agent_object_id* (fallback, used
       when the Graph payload lacks UPN or *agent_upn* is not configured).

    Also filters out:

    * Messages where ``from`` is ``"unknown"`` (system messages with null from field).
    * Messages whose ``message_id`` is in *sent_message_ids* (echo prevention
      for delegated mode).
    * Messages whose content starts with ``[EntraBot]`` (legacy literal-prefix
      filter, kept for backward compatibility; ineffective once messages are
      wrapped with the default XPIA envelope, since the prefix no longer
      leads the raw content). Sender identity matching, ``sent_message_ids``,
      and read cursors are what provide effective dedup.

    All filtering is client-side — Graph API ``$filter`` is unreliable for chat
    messages. Display names are user-mutable and localizable and MUST NOT
    be used as identity in filter / dedup / authorization / routing code paths.
    """
    exclude_ids = sent_message_ids or set()

    return [
        m
        for m in messages
        if not is_agent_message(m, agent_upn=agent_upn, agent_object_id=agent_object_id)
        and m.get("from") != "unknown"
        and m.get("message_id") not in exclude_ids
        and not (m.get("content", "").strip().startswith("[EntraBot]"))
    ]
