# Configuration Reference

EntraBot is configured entirely through environment variables prefixed `ENTRABOT_`. There is no separate configuration-file schema — `.env` is just a plain `KEY=value` file that setup writes (into the project root for a cloned repository), and every value in it becomes a process environment variable.

`src/entrabot/config.py` loads configuration on first import (`_load_dotenv()`), one `KEY=value` line at a time, skipping blanks and `#` comments, and never overwrites a variable that is already set in the process environment. It reads, in this order: `~/.entrabot/global.env` (`$ENTRABOT_HOME/global.env`; shared tenant and Blueprint keys, when present), then the first per-agent `.env` it finds among `$ENTRABOT_ENV_FILE`, the clone's own `.env`, `$ENTRABOT_HOME/.env` (default `~/.entrabot/.env`) and `./.entrabot/.env`. Because earlier values are never overwritten, a shell-exported value wins over both files, and `global.env` wins over the per-agent file for a key in both. Files are read as data (`KEY=value` lines), never executed. So an operator can override any `.env` value for a single run with `ENTRABOT_LOG_LEVEL=DEBUG python -m entrabot` (or similar) without editing the file.

Configuration is not a value frozen once at boot. `get_config()` calls `EntraBotConfig.from_env()` fresh every time it's invoked, building a new immutable `EntraBotConfig` dataclass instance from whatever is in `os.environ` **at that moment**. In practice this means:

- Values set before the process starts (shell export, `.env`, systemd `Environment=`, etc.) are what most code sees, because little in this codebase changes `os.environ` after boot: `_load_dotenv()` itself, the containment launcher (which sets `ENTRABOT_CONTAINED`, the proxy variables and `TMPDIR` for the contained server), the Copilot SDK harness (which overlays the `.env` of the agent it was started for), and the telemetry start-up (which sets the distro's three Azure Monitor switches, below).
- Tests and scripts that call `os.environ[...] = ...` and then call `get_config()` again will see the change immediately — there is no cached singleton to invalidate.
- The returned `EntraBotConfig` instance itself is `frozen=True` (immutable) — once you have one, its fields cannot change. Call `get_config()` again to see a new read of the environment.

## Identity and tenant

| Variable | Description |
|---|---|
| `ENTRABOT_TENANT_ID` | Entra tenant GUID the Blueprint, Agent Identity, and Agent User all live in. |
| `ENTRABOT_BLUEPRINT_APP_ID` | Application (client) ID of the Agent Identity Blueprint app registration. |
| `ENTRABOT_BLUEPRINT_OBJECT_ID` | Directory object ID of the Blueprint **application object** (not the BlueprintPrincipal/service-principal object). This is the object ID you get back when creating the application registration itself. |
| `ENTRABOT_BLUEPRINT_CERT_THUMBPRINT` | Base64url-encoded SHA-256 DER thumbprint of the Blueprint's signing certificate. Used as the `x5t#S256` header on every JWT client-assertion, on every platform (macOS, Linux, Windows). |
| `ENTRABOT_BLUEPRINT_CERT_SHA1` | 40-character hex SHA-1 thumbprint of the same certificate. Locates the certificate and its private key in this account's store: on Windows the certificate and its non-exportable CNG key in the Windows Certificate Store, which indexes by SHA-1, not SHA-256; on macOS and Linux the Keychain or keyring item that holds the certificate and its key together. Without it, macOS and Linux sign with the account's older single key (a setup from before the wizard). |
| `ENTRABOT_BLUEPRINT_KSP` | Where setup created the key: `tpm` or `software` on Windows, `keychain` or `keyring` on macOS and Linux. Recorded for reference; the runtime does not use it. |
| `ENTRABOT_AGENT_ID` | Agent Identity's application (client) ID — the `client_id` used in the Hop 1 → Hop 2 token exchange. |
| `ENTRABOT_AGENT_OBJECT_ID` | Agent Identity's service-principal object ID. |
| `ENTRABOT_AGENT_USER_ID` | Agent User's directory object ID (the real Entra user account the agent authenticates as). |
| `ENTRABOT_AGENT_UPN` / `ENTRABOT_AGENT_USER_UPN` | The Agent User's UPN, used for stable self/peer identification in Teams (display names can change; UPN doesn't). `ENTRABOT_AGENT_UPN` is the canonical, rename-safe name; `ENTRABOT_AGENT_USER_UPN` is the historical alias kept for existing `.env` files. If both are set, `ENTRABOT_AGENT_UPN` wins. |
| `ENTRABOT_CLIENT_ID` | MSAL client ID used only in `delegated` mode (interactive/device-code auth as the human). |
| `ENTRABOT_AUTHORITY` | MSAL authority URL for delegated-mode auth. Defaults to `https://login.microsoftonline.com/common`. |

## Sponsor / human owner

The human "sponsor" behind an Agent User can be one person or several (e.g. a shared Agent User used by a small team). Each attribute has a singular and a plural form:

| Variable | Description |
|---|---|
| `ENTRABOT_HUMAN_USER_ID` | Single sponsor's Entra object ID. |
| `ENTRABOT_HUMAN_USER_IDS` | Comma-separated list of sponsor object IDs, for multi-sponsor setups. |
| `ENTRABOT_HUMAN_UPN` | Single sponsor's UPN. |
| `ENTRABOT_HUMAN_UPNS` | Comma-separated list of sponsor UPNs. |
| `ENTRABOT_HUMAN_USER_TENANT_IDS` | Comma-separated list of tenant IDs, index-aligned with the sponsor ID/UPN lists (for cross-tenant sponsors). |
| `ENTRABOT_HUMAN_USER_MAILS` | Comma-separated list of sponsor mail addresses. |
| `ENTRABOT_HUMAN_USER_TYPES` | Comma-separated list of sponsor account types (e.g. member/guest), index-aligned with the ID/UPN lists. |

Precedence and list rules:

- The plural CSV variables (`_IDS`, `_UPNS`) take precedence when set. If a plural variable is empty or unset, it falls back to parsing the corresponding singular variable (`ENTRABOT_HUMAN_USER_ID` / `ENTRABOT_HUMAN_UPN`) as a one-item (or comma-separated) list.
- The server takes its sponsors from the directory (the Agent Identity's sponsors), not from these variables, when it checks senders and recipients and when it sends the daily summary. An Agent User summary is not sent when the directory gives no sponsor address; a manually triggered delegated summary uses `.env`'s first `ENTRABOT_HUMAN_USER_MAILS` address. `--diagnose` warns when `.env` names a sponsor the directory doesn't list ("Agent sponsor").
- `ENTRABOT_HUMAN_USER_TENANT_IDS` and `ENTRABOT_HUMAN_USER_TYPES` are parsed preserving empty entries between commas (rather than dropping them), because they are **parallel lists**: position *N* in the tenant-IDs list corresponds to position *N* in the sponsor-IDs/UPNs list. Dropping an empty entry would silently misalign every sponsor after it.

## Runtime mode and behavior

| Variable | Description |
|---|---|
| `ENTRABOT_MODE` | Validated but **not currently consumed by `_init_auth`** — it does not select the auth path (credential presence and `ENTRABOT_SKIP_PROVISIONING` do that). Valid values: `auto` (default), `delegated`, `agent_user`. The historical `bot` mode was removed (Bot Framework gateway bypassed the Agent Identity model) and setting `ENTRABOT_MODE=bot` now fails loudly with `RemovedModeError` rather than silently falling back. Any other unrecognized value falls back to `auto`. |
| `ENTRABOT_SKIP_PROVISIONING` | Truthy values `true`, `1`, or `yes` (case-insensitive) bypass the Agent User three-hop fast path at boot. MSAL delegated auth is then attempted instead when `ENTRABOT_CLIENT_ID` is configured. |
| `ENTRABOT_LOG_LEVEL` | Python logging level name. Defaults to `INFO`. |
| `ENTRABOT_XPIA_WRAP_ENABLE` | Enabled by default — external content (Teams, email, Files, Work IQ) is wrapped through the XPIA boundary. Set to `false`, `0`, `no`, or `off` (case-insensitive) to disable the wrap as a rollback path. See [Security Boundaries](../architecture/security-boundaries.md) and the [Security (XPIA) API Reference](../reference/api/security.md). |
| `ENTRABOT_REACTION_NOTIFICATIONS` | Enabled by default — the Teams poll pushes a notification when someone reacts to one of the agent's own messages. Set to `false`, `0`, `no`, or `off` (case-insensitive) to turn those notifications off. Reactions stay visible through `read_teams_messages`, and the reaction tools are unaffected. Turning it back on announces only reactions made within the last hour, not what accumulated while it was off. See [Reaction notifications](../architecture/messaging-and-delivery.md#reaction-notifications). |

## Files limits

| Variable | Description |
|---|---|
| `ENTRABOT_FILES_MAX_TEXT_BYTES` | Caps the text a Files read returns, in bytes. Defaults to `200000`. Longer content is truncated and flagged with `truncated`. A zero, negative, or unparseable value falls back to the default and logs a warning. |
| `ENTRABOT_FILES_MAX_PDF_BYTES` | Largest PDF `read_file` will download, in bytes. Defaults to `52428800` (50 MiB). |
| `ENTRABOT_FILES_MAX_WORKBOOK_CELLS` | Most cells one `read_workbook_range` call can read. Defaults to `5000`. Larger requests fail with `WorkbookRangeTooLargeError` before any cell data is fetched. A zero, negative, or unparseable value falls back to the default and logs a warning. |

## Outbound policy, containment, token age and telemetry

These are read where they are used, not by `EntraBotConfig`, except the telemetry switches. Values and defaults are listed in the [Configuration reference](../reference/configuration.md#outbound-policy-containment-and-telemetry).

- **Recipient policy.** `ENTRABOT_OUTBOUND_ALLOW` lists the addresses or domains, beyond sponsors, the requesting chat and the home tenant, that `send_email`, `create_chat`, `add_teams_member`, `share_file` and the daily summary may reach. `ENTRABOT_HOME_DOMAINS` names the home tenant's domains when Microsoft's sign-in discovery shouldn't be relied on. See [Security Boundaries](../architecture/security-boundaries.md#outbound-recipient-policy).
- **Containment.** `ENTRABOT_CONTAINMENT`, `ENTRABOT_SANDBOX_EXTRA_HOSTS`, `ENTRABOT_SANDBOX_EXTRA_READ`, `ENTRABOT_SANDBOX_EXTRA_ENV`, `ENTRABOT_MXC_EXECUTOR` and `ENTRABOT_MXC_SHA256` are read by the launcher when the server starts. See [Process Containment](containment.md).
- **Token age.** `ENTRABOT_TOKEN_MAX_AGE_SECONDS` (default 600, clamped to 60–3300) is how old the agent's token may get before the server signs in again. Lower means a disabled agent stops sooner, at the cost of more sign-ins.
- **Agent 365 telemetry.** `ENTRABOT_A365_OBSERVABILITY_ENABLED` and `ENTRABOT_A365_EXPORT_ENABLED` are written by setup when you switch on Agent 365 integration (`--configure-a365`), once the agent's token carries the permission; `ENTRABOT_A365_CONSOLE_ENABLED` prints spans to standard error for debugging; `ENTRABOT_A365_SERVICE_NAMESPACE` sets `service.namespace`. Before it starts the Microsoft OpenTelemetry Distro, Entrabot sets `MICROSOFT_OTEL_SDKSTATS_DISABLED`, `APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL` and `APPLICATIONINSIGHTS_CONTROLPLANE_DISABLED` to `true` unless they are already set; they stop the distro's own calls to Azure Monitor. See [Microsoft Agent 365](../platform-docs/microsoft-agent-365.md#telemetry-and-the-agent-365-registry).

## Local paths

| Variable | Description |
|---|---|
| `ENTRABOT_LOG_DIR` | Directory for log files. |
| `ENTRABOT_AUDIT_DIR` | Directory for audit-log output. |
| `ENTRABOT_DATA_DIR` | Root directory for `LocalBackend` operational data, including the `watched_chats` list and the email cursor. With `BlobBackend` active, those two live in Blob and any local copies are ignored. The per-machine `.singleton.lock` is the one thing that stays here either way. |

If any of these is unset, it defaults to a platform-specific subdirectory:

- **macOS/Linux:** `~/.entrabot/logs`, `~/.entrabot/audit`, `~/.entrabot/data`.
- **Windows:** `%LOCALAPPDATA%\entrabot\logs`, `%LOCALAPPDATA%\entrabot\audit`, `%LOCALAPPDATA%\entrabot\data` (falling back to `<home>\AppData\Local\entrabot\...` if `%LOCALAPPDATA%` isn't set).

## Storage backend

| Variable | Description |
|---|---|
| `ENTRABOT_KEEP_MEMORY_LOCAL` | Truthy values `true`, `1`, or `yes` force the local filesystem backend even when blob settings are present. |
| `ENTRABOT_BLOB_ENDPOINT` | Azure Blob Storage account endpoint URL. |
| `ENTRABOT_BLOB_CONTAINER` | Azure Blob Storage container name. |

`get_backend()` in `src/entrabot/storage/backend.py` resolves the backend on every call using this exact order:

1. `ENTRABOT_KEEP_MEMORY_LOCAL` is truthy → `LocalBackend` (explicit escape hatch, checked first).
2. Both `ENTRABOT_BLOB_ENDPOINT` and `ENTRABOT_BLOB_CONTAINER` are set → `BlobBackend`, using the Agent User's storage-scope three-hop token.
3. Neither is set → `LocalBackend` rooted at `ENTRABOT_DATA_DIR` (or its platform default).
4. Exactly one of `ENTRABOT_BLOB_ENDPOINT` / `ENTRABOT_BLOB_CONTAINER` is set → **fails closed** with `BackendMisconfiguredError` rather than silently falling back to local. A half-configured cloud setup is treated as a misconfiguration that must be fixed, not tolerated.

Almost all of Entrabot's operational state routes through the resolved backend:

- **Routed through `MemoryBackend`** (so it moves to Blob when configured): interaction logs and daily summaries (`tools/interaction_log.py`, `tools/daily_summary.py`), outstanding promises (`tools/promises.py`), the per-chat Teams poll delivery cursor (`tools/chat_cursors.py`), and the `watched_chats` list and email cursor (`tools/poll_state.py`).
- **Always local, regardless of backend**: `.singleton.lock` under `ENTRABOT_DATA_DIR`, a per-machine process lock.

See [Storage Configuration and Migration](storage-configuration.md) for backend selection and migration guidance, and [Reference: Configuration](../reference/configuration.md) for the compact lookup in the Reference section.
