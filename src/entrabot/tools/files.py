"""Microsoft Graph Files API — read, comment, list, resolve.

PR1 surface (Scenario 1: read SharePoint spec, comment for clarification):

- ``resolve_file_url`` — share URL → ``FileRef`` (drive_id, item_id, site_id, kind)
- ``list_recent_files`` — ``/me/drive/sharedWithMe`` with denylist post-filter
- ``read_file`` — auto-detect format; .md/.txt/.html raw, .docx via PDF
  conversion + ``pypdf``, .pdf via direct ``pypdf``, Excel and PowerPoint
  rejected
- ``list_workbook_worksheets`` / ``read_workbook_range`` — bounded, read-only
  Excel access through the Graph Workbook API
- ``add_file_comment`` — Files-only comment (beta endpoint), Word + Excel
  on OneDrive-Business / SharePoint, rejects .pptx, personal OneDrive,
  folder driveItems

PR2 (Scenario 2: author + upload + share) shipped in a later commit. Excel
writes remain out of scope here. This module's contract:

- All public functions are ``async``.
- All public functions take ``*, token: str, transport=None`` so the
  MCP wrapper supplies the token from ``acquire_agent_user_token`` and
  tests can inject a respx-driven transport.
- 429 retry handled by ``RetryOn429Transport`` (existing). Read tools
  pass ``allow_5xx_retry=True`` per D6; mutations leave it ``False``
  (fail-fast on 5xx).
- Module boundary: never imports ``tools.teams``. The chat-reply leg
  for D1 is the model's job — call ``add_file_comment`` and
  ``send_teams_message`` separately.
- Beta surface isolated to ``add_file_comment`` only — see
  ``GRAPH_BETA_HOST`` constant.
- Audit logging via ``_audit_graph_call`` async context manager (DRY).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, cast
from urllib.parse import quote, urlparse

import httpx

from entrabot.errors import (
    FileNotFoundError,
    FileTooLargeError,
    GraphFilesError,
    InvalidWorkbookRangeError,
    MissingPermissionError,
    NoActiveSponsorChannelError,
    RequesterNotInChatError,
    RequesterNotSponsorError,
    SiteNotAllowedError,
    SponsorChannelMismatchError,
    TokenExpiredError,
    UnsupportedCommentFormatError,
    UnsupportedReadFormatError,
    UrlNotResolvableError,
    WorkbookRangeTooLargeError,
)
from entrabot.tools.audit import log_event
from entrabot.tools.rate_limit import RetryOn429Transport, proxied_async_transport
from entrabot.tools.text_limits import DEFAULT_MAX_TEXT_BYTES, max_text_bytes, truncate_utf8
from entrabot.tools.worksheet_names import (
    MAX_WORKBOOK_COLUMN,
    MAX_WORKBOOK_ROW,
    column_number,
    is_valid_worksheet_name,
)

logger = logging.getLogger("entrabot.tools.files")

GRAPH_V1_HOST = "https://graph.microsoft.com/v1.0"
GRAPH_BETA_HOST = "https://graph.microsoft.com/beta"  # comments only; isolate

# Default budgets — overridable via env. Plan §"Failure-mode registry":
# ENTRABOT_FILES_MAX_TEXT_BYTES (200KB, see text_limits) caps extracted text
# per read_file; ENTRABOT_FILES_MAX_PDF_BYTES (50 MiB) refuses to download
# a PDF exceeding that size (P1).
DEFAULT_MAX_PDF_BYTES = 52_428_800  # 50 MiB
# ENTRABOT_FILES_MAX_WORKBOOK_CELLS caps cells per read_workbook_range. Each
# cell comes back three times (values, text, formulas), so this is sized to
# usually fit inside DEFAULT_MAX_TEXT_BYTES rather than to be truncated by it.
DEFAULT_MAX_WORKBOOK_CELLS = 5_000

DriveKind = Literal["onedrive_personal", "onedrive_business", "sharepoint"]
ReadFormat = Literal["raw", "auto"]
ConflictBehavior = Literal["rename", "replace", "fail"]
ShareRole = Literal["read", "write"]

_ALLOWED_CONFLICT_BEHAVIORS = {"rename", "replace", "fail"}


# ───────────────────────────────────────────────────────────────────────
# Public dataclasses
# ───────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class OneDriveTarget:
    """Upload target: agent's own OneDrive (no SharePoint permission needed)."""

    folder_path: str = "/"


@dataclass(frozen=True)
class SharePointTarget:
    """Upload target: named SharePoint site library (site_id denylist applied)."""

    site_id: str
    drive_id: str
    folder_path: str = "/"


@dataclass(frozen=True)
class SharePermission:
    """Result of ``share_file`` — keep permission_id for unshare_file."""

    permission_id: str
    role: ShareRole
    recipient_email: str
    web_url: str | None = None
    expiration_at: str | None = None


@dataclass(frozen=True)
class UnshareResult:
    """Only report the outcome and a stable reason, never directory or Graph details."""

    status: Literal["revoked", "already_absent", "denied", "failed"]
    error_type: str | None = None


@dataclass(frozen=True)
class FileRef:
    """Stable handle to a driveItem.

    Carries ``site_id`` (eng-review A2): the resolver does the site
    lookup once and downstream tools (read, comment, share) never
    re-resolve. ``site_id`` is ``None`` for OneDrive (personal or
    business) and populated for SharePoint.
    """

    drive_id: str
    item_id: str
    name: str
    mime_type: str
    kind: DriveKind
    site_id: str | None = None
    web_url: str | None = None
    size_bytes: int | None = None


@dataclass(frozen=True)
class FileSummary:
    """One row of ``/me/drive/sharedWithMe``."""

    drive_id: str
    item_id: str
    name: str
    web_url: str
    mime_type: str
    size_bytes: int
    modified_at: str
    shared_by: str | None
    site_id: str | None = None


@dataclass(frozen=True)
class RecentFilesPage:
    """Result of ``list_recent_files``.

    ``denied_count`` (eng-review A2) is the number of files filtered
    out by the operator denylist — surfaced so the model can tell the
    user "I see N more files but my operator denied those sites."
    """

    files: list[FileSummary]
    denied_count: int


@dataclass(frozen=True)
class FileContent:
    """Result of ``read_file``."""

    drive_id: str
    item_id: str
    name: str
    mime_type: str
    text: str
    page_count: int | None
    truncated: bool


@dataclass(frozen=True)
class WorkbookWorksheets:
    """Result of ``list_workbook_worksheets``.

    Worksheet names are authored by whoever wrote the file, so they live only
    inside the wrapped ``text``. Everything else here is caller-supplied or a
    number.
    """

    drive_id: str
    item_id: str
    name: str
    text: str
    worksheet_count: int
    truncated: bool


@dataclass(frozen=True)
class WorkbookRange:
    """Result of ``read_workbook_range``.

    ``text`` is the wrapped JSON body: the worksheet, the Graph-returned
    address (which embeds the sheet name), and the ``values`` / ``text`` /
    ``formulas`` grids. Only caller-supplied ids and row/column counts sit
    outside the envelope.
    """

    drive_id: str
    item_id: str
    name: str
    text: str
    row_count: int
    column_count: int
    truncated: bool


@dataclass(frozen=True)
class CommentResult:
    """Result of ``add_file_comment``.

    Files-only after eng-review A1 — there is no chat-reply leg here.
    The model orchestrates the chat reply with ``send_teams_message``
    if it wants one.
    """

    comment_id: str
    content: str
    web_url: str | None = None


# ───────────────────────────────────────────────────────────────────────
# Helpers
# ───────────────────────────────────────────────────────────────────────


def _denied_sites() -> frozenset[str]:
    """Read ``ENTRABOT_FILES_DENIED_SITES`` as a normalized set.

    Separator is ``;`` (semicolon), NOT comma — Graph site IDs already
    contain commas (``{host},{site-collection},{web}``).
    """
    raw = os.environ.get("ENTRABOT_FILES_DENIED_SITES", "")
    return frozenset(s.strip() for s in raw.split(";") if s.strip())


def _check_site_allowed(site_id: str | None) -> None:
    """Raise ``SiteNotAllowedError`` if the site is in the denylist.

    Pure local — no Graph call. ``None`` (OneDrive) is always allowed.
    """
    if site_id is None:
        return
    denied = _denied_sites()
    if site_id in denied:
        raise SiteNotAllowedError(site_id)


def site_denylist_configured() -> bool:
    """Return whether ``ENTRABOT_FILES_DENIED_SITES`` lists any site."""
    return bool(_denied_sites())


def _site_guid(site_id: str) -> str:
    """Return the site GUID from a bare GUID or ``{host},{site},{web}``, for comparing."""
    parts = site_id.strip().lower().split(",")
    return parts[1].strip() if len(parts) > 1 else parts[0]


def _site_is_denied(site_id: str, denied: frozenset[str]) -> bool:
    guid = _site_guid(site_id)
    return any(_site_guid(entry) == guid for entry in denied)


def _graph_item_url(drive_id: str, item_id: str) -> str:
    """Build a driveItem URL from IDs that may come from the model.

    Encoding stops ``/``, ``?`` and ``#`` from changing the path. A bare dot segment
    survives encoding and would be normalized out of the URL, so it is refused.
    """
    if drive_id in {".", ".."} or item_id in {".", ".."}:
        raise InvalidWorkbookRangeError("drive_id and item_id must be Graph IDs")
    return f"{GRAPH_V1_HOST}/drives/{quote(drive_id, safe='')}/items/{quote(item_id, safe='')}"


async def _enforce_item_site(
    client: httpx.AsyncClient,
    *,
    drive_id: str,
    item_id: str,
    token: str,
) -> None:
    """Apply the denylist to the item's real site, as Graph reports it.

    Caller-supplied ``site_id`` values can't be trusted, because an empty one is always
    allowed. No denylist means no Graph call. With one, anything short of a confirmed
    allowed site raises, so the caller doesn't proceed.
    """
    denied = _denied_sites()
    if not denied:
        return
    target = f"{drive_id}:{item_id}"
    resp = await client.get(
        f"{_graph_item_url(drive_id, item_id)}?$select=id,parentReference",
        headers=_bearer(token),
    )
    if resp.status_code != 200:
        _raise_for_files_error(resp, target=target, scope="Files.Read")
    try:
        body = resp.json()
    except ValueError:
        body = None
    parent = body.get("parentReference") if isinstance(body, dict) else None
    site_id = parent.get("siteId") if isinstance(parent, dict) else None
    if not isinstance(site_id, str) or not site_id.strip():
        raise GraphFilesError(
            resp.status_code,
            "couldn't confirm the file's site for the operator denylist "
            "(ENTRABOT_FILES_DENIED_SITES), so the request was refused",
        )
    if _site_is_denied(site_id, denied):
        raise SiteNotAllowedError(site_id)


async def check_item_site_allowed(
    *,
    drive_id: str,
    item_id: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Raise unless the item's real site is allowed. No denylist means no Graph call."""
    if not site_denylist_configured():
        return
    _graph_item_url(drive_id, item_id)
    async with (
        _audit_graph_call("check_item_site", f"{drive_id}:{item_id}"),
        _client(transport, allow_5xx_retry=True) as client,
    ):
        await _enforce_item_site(client, drive_id=drive_id, item_id=item_id, token=token)


def _max_pdf_bytes() -> int:
    raw = os.environ.get("ENTRABOT_FILES_MAX_PDF_BYTES")
    try:
        return int(raw) if raw else DEFAULT_MAX_PDF_BYTES
    except ValueError:
        return DEFAULT_MAX_PDF_BYTES


def _max_workbook_cells() -> int:
    """Return the cell cap. A cap that isn't a positive integer can't be meant."""
    raw = os.environ.get("ENTRABOT_FILES_MAX_WORKBOOK_CELLS")
    if not raw:
        return DEFAULT_MAX_WORKBOOK_CELLS
    try:
        cap = int(raw)
    except ValueError:
        cap = 0
    if cap < 1:
        logger.warning(
            "ENTRABOT_FILES_MAX_WORKBOOK_CELLS must be a positive integer; using %d",
            DEFAULT_MAX_WORKBOOK_CELLS,
        )
        return DEFAULT_MAX_WORKBOOK_CELLS
    return cap


def _share_id_from_url(url: str) -> str:
    """Encode ``url`` per Graph's ``/shares/{share-id}`` shape.

    Per https://learn.microsoft.com/en-us/graph/api/shares-get :
    base64url(url), strip ``=`` padding, prefix with ``u!``.
    """
    encoded = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii")
    return "u!" + encoded.rstrip("=")


def _classify_drive_kind(parent_ref: dict | None, drive_type: str | None) -> DriveKind:
    """Decide if a driveItem is OneDrive personal/business or SharePoint.

    Graph's ``parentReference.driveType`` is the canonical source:
    ``personal``, ``business``, ``documentLibrary`` (SharePoint).
    ``parentReference.siteId`` being present also indicates SharePoint.
    """
    parent_ref = parent_ref or {}
    site_id = parent_ref.get("siteId")
    if site_id:
        return "sharepoint"
    dt = (drive_type or parent_ref.get("driveType") or "").lower()
    if dt == "personal":
        return "onedrive_personal"
    return "onedrive_business"  # default for missing/business/other


def _extension(name: str) -> str:
    """Lowercase file extension including leading dot, or empty string."""
    name = name or ""
    idx = name.rfind(".")
    if idx < 0:
        return ""
    return name[idx:].lower()


def _contains_control_char(value: str) -> bool:
    return any(ord(char) < 0x20 for char in value)


def _validate_upload_path_part(value: str, *, label: str, allow_slash: bool) -> None:
    if _contains_control_char(value):
        raise ValueError(f"{label} contains a control character")
    if "\n" in value or "\r" in value:
        raise ValueError(f"{label} contains a newline")
    if ":" in value:
        raise ValueError(f"{label} contains ':'")
    if "\\" in value:
        raise ValueError(f"{label} contains '\\'")
    if ".." in value:
        raise ValueError(f"{label} contains '..'")
    if "#" in value:
        raise ValueError(f"{label} contains '#'")
    if "?" in value:
        raise ValueError(f"{label} contains '?'")
    if not allow_slash and "/" in value:
        raise ValueError(f"{label} contains '/'")


def _validate_conflict_behavior(conflict_behavior: str) -> ConflictBehavior:
    if conflict_behavior not in _ALLOWED_CONFLICT_BEHAVIORS:
        raise ValueError("conflict_behavior must be one of: fail, rename, replace")
    return cast(ConflictBehavior, conflict_behavior)


def _encoded_upload_path(folder_path: str, file_name: str) -> str:
    if not file_name:
        raise ValueError("file_name is required")
    if file_name.startswith("/"):
        raise ValueError("file_name must not start with '/'")

    _validate_upload_path_part(file_name, label="file_name", allow_slash=False)
    _validate_upload_path_part(folder_path, label="folder_path", allow_slash=True)

    folder = folder_path.strip("/")
    if folder:
        segments = folder.split("/")
        if any(segment == "" for segment in segments):
            raise ValueError("folder_path contains an empty segment")
        encoded_segments = [quote(segment, safe="") for segment in segments]
    else:
        encoded_segments = []

    encoded_file_name = quote(file_name, safe="")
    return "/" + "/".join([*encoded_segments, encoded_file_name])


def _build_upload_url(
    target: OneDriveTarget | SharePointTarget,
    file_name: str,
    *,
    conflict_behavior: ConflictBehavior,
    endpoint: Literal["content", "createUploadSession"] = "content",
) -> str:
    """Build a Graph upload URL after fail-closed validation and encoding."""
    conflict_behavior = _validate_conflict_behavior(conflict_behavior)
    drive_prefix = (
        f"/drives/{quote(target.drive_id, safe='')}"
        if isinstance(target, SharePointTarget)
        else "/me/drive"
    )
    path_spec = _encoded_upload_path(target.folder_path, file_name)
    url = f"{GRAPH_V1_HOST}{drive_prefix}/root:{path_spec}:/{endpoint}"
    if endpoint == "content":
        url = f"{url}?@microsoft.graph.conflictBehavior={conflict_behavior}"
    return url


def _make_transport(*, allow_5xx_retry: bool = False) -> httpx.AsyncBaseTransport:
    """Wrap a plain httpx transport with the rate-limit retry layer."""
    return RetryOn429Transport(
        wrapped=proxied_async_transport(),
        allow_5xx_retry=allow_5xx_retry,
    )


def _client(
    transport: httpx.AsyncBaseTransport | None,
    *,
    allow_5xx_retry: bool = False,
) -> httpx.AsyncClient:
    """Construct an ``httpx.AsyncClient`` honoring caller-supplied transport.

    Tests inject a respx transport directly (it already mocks the
    network) — they should pass that transport unwrapped. Production
    callers leave ``transport=None`` so we wrap the default transport
    with the rate-limit retry layer.
    """
    if transport is None:
        transport = _make_transport(allow_5xx_retry=allow_5xx_retry)
    return httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(30.0))


@asynccontextmanager
async def _audit_graph_call(
    verb: str,
    resource: str,
    *,
    metadata: dict | None = None,
) -> AsyncIterator[None]:
    """C3: single audit-log point for every Graph Files call.

    Emits ``outcome="pending"`` before the body runs and ``"success"``
    or ``"failure"`` after. Replaces nine ad-hoc ``log_event`` blocks.
    """
    log_event(
        action=f"files.{verb}",
        resource=resource,
        outcome="pending",
        metadata=metadata or {},
    )
    try:
        yield
    except Exception as exc:
        log_event(
            action=f"files.{verb}",
            resource=resource,
            outcome="failure",
            metadata={**(metadata or {}), "error": type(exc).__name__, "message": str(exc)},
        )
        raise
    else:
        log_event(
            action=f"files.{verb}",
            resource=resource,
            outcome="success",
            metadata=metadata or {},
        )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _raise_for_files_error(resp: httpx.Response, *, target: str, scope: str) -> None:
    """Map a non-2xx Graph response onto the FilesError hierarchy."""
    status = resp.status_code
    if status == 401:
        raise TokenExpiredError(
            "Agent User token expired during Files Graph call — re-acquire via three-hop flow"
        )
    if status == 404:
        raise FileNotFoundError(target)
    if status == 403:
        raise MissingPermissionError(scope)
    try:
        body = resp.json()
        msg = json.dumps(body)
    except Exception:
        msg = resp.text or f"HTTP {status}"
    raise GraphFilesError(status, msg)


# ───────────────────────────────────────────────────────────────────────
# Tool 1 — resolve_file_url
# ───────────────────────────────────────────────────────────────────────


async def resolve_file_url(
    url: str,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FileRef:
    """Resolve a SharePoint / OneDrive / shared-link URL to a ``FileRef``.

    Uses ``GET /shares/{share-id}/driveItem`` (eng-review A3) — one
    call covers SharePoint URLs, OneDrive personal/business URLs, and
    shared-link URLs, and the response includes ``parentReference.siteId``
    and ``parentReference.driveId`` for free.

    Errors:
    - ``UrlNotResolvableError`` — empty / malformed URL
    - ``FileNotFoundError`` — Graph 404
    - ``SiteNotAllowedError`` — resolved site is in the operator denylist
    - ``MissingPermissionError`` — Graph 403
    """
    if not url or not isinstance(url, str):
        raise UrlNotResolvableError(str(url), "empty or non-string URL")
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        raise UrlNotResolvableError(url, "no scheme or hostname")
    if parsed.scheme not in ("http", "https"):
        raise UrlNotResolvableError(url, f"unsupported scheme {parsed.scheme!r}")

    share_id = _share_id_from_url(url.strip())
    request_url = f"{GRAPH_V1_HOST}/shares/{share_id}/driveItem"

    async with _audit_graph_call("resolve_file_url", url):
        async with _client(transport, allow_5xx_retry=True) as client:
            resp = await client.get(request_url, headers=_bearer(token))

        if resp.status_code != 200:
            _raise_for_files_error(resp, target=url, scope="Files.Read")

        data = resp.json()
        parent_ref = data.get("parentReference") or {}
        drive_id = parent_ref.get("driveId") or ""
        item_id = data.get("id") or ""
        if not drive_id or not item_id:
            raise UrlNotResolvableError(url, "Graph returned a driveItem without drive_id/item_id")

        site_id = parent_ref.get("siteId") or None
        kind = _classify_drive_kind(parent_ref, parent_ref.get("driveType"))
        # Drop the {site}/-style suffix that Graph sometimes adds.
        if site_id and "," in site_id:
            # Graph returns "{tenantHost},{siteCollectionId},{siteId}".
            # Keep the full triple — that's the canonical site identifier.
            pass

        if site_id:
            _check_site_allowed(site_id)

        mime = ((data.get("file") or {}).get("mimeType")) or "application/octet-stream"
        return FileRef(
            drive_id=drive_id,
            item_id=item_id,
            name=str(data.get("name") or ""),
            mime_type=mime,
            kind=kind,
            site_id=site_id,
            web_url=data.get("webUrl"),
            size_bytes=data.get("size"),
        )


# ───────────────────────────────────────────────────────────────────────
# Tool 2 — list_recent_files
# ───────────────────────────────────────────────────────────────────────


def _summary_from_drive_item(item: dict) -> FileSummary | None:
    """Build a ``FileSummary`` from a ``/sharedWithMe`` row.

    Returns ``None`` for items without a remoteItem facet (folders /
    non-file shares).
    """
    remote = item.get("remoteItem") or item
    parent_ref = remote.get("parentReference") or {}
    drive_id = parent_ref.get("driveId") or ""
    item_id = remote.get("id") or ""
    file_facet = remote.get("file") or {}
    if not drive_id or not item_id or not file_facet:
        return None  # folder or non-file share

    shared_by = None
    shared_facet = remote.get("shared") or item.get("shared") or {}
    sharer = (shared_facet.get("sharedBy") or {}).get("user") or {}
    shared_by = sharer.get("displayName") or sharer.get("email")

    site_id = parent_ref.get("siteId") or None
    return FileSummary(
        drive_id=drive_id,
        item_id=item_id,
        name=str(remote.get("name") or ""),
        web_url=str(remote.get("webUrl") or ""),
        mime_type=str(file_facet.get("mimeType") or "application/octet-stream"),
        size_bytes=int(remote.get("size") or 0),
        modified_at=str(remote.get("lastModifiedDateTime") or ""),
        shared_by=shared_by,
        site_id=site_id,
    )


async def list_recent_files(
    limit: int = 25,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> RecentFilesPage:
    """List files recently shared with the Agent User.

    Calls ``/me/drive/sharedWithMe`` and post-filters with the
    operator denylist; ``denied_count`` (eng-review A2) is surfaced on
    the result so the model can tell the user "N more files exist on
    sites my operator denied."
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    request_url = f"{GRAPH_V1_HOST}/me/drive/sharedWithMe?$top={limit}"

    files: list[FileSummary] = []
    denied_count = 0

    async with _audit_graph_call("list_recent_files", "me/drive/sharedWithMe"):
        async with _client(transport, allow_5xx_retry=True) as client:
            resp = await client.get(request_url, headers=_bearer(token))

        if resp.status_code != 200:
            _raise_for_files_error(resp, target="sharedWithMe", scope="Files.Read.All")

        denied = _denied_sites()
        for raw in resp.json().get("value", []):
            summary = _summary_from_drive_item(raw)
            if summary is None:
                continue
            if summary.site_id and summary.site_id in denied:
                denied_count += 1
                continue
            files.append(summary)

    return RecentFilesPage(files=files, denied_count=denied_count)


# ───────────────────────────────────────────────────────────────────────
# Tool 3 — read_file
# ───────────────────────────────────────────────────────────────────────


# Extensions read raw as text/markdown.
_RAW_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".html", ".htm"})

# Graph's Excel API reads Office Open XML workbooks only; ``.xls`` is not one.
_WORKBOOK_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".xlsm"})

# Extensions rejected with a hint to the right tool / chat fallback.
_PPT_EXTENSIONS: frozenset[str] = frozenset({".pptx", ".ppt"})


_XLS_HINT = "Graph's Excel API doesn't support legacy .xls files; convert it to .xlsx first."


def _wrap_source(file_ref: FileRef) -> str:
    """Provenance attribute for the XPIA envelope around a file's content."""
    if file_ref.web_url:
        return f"file:{file_ref.web_url}"
    return f"file:{file_ref.drive_id}:{file_ref.item_id}"


def _extract_pdf_text(data: bytes) -> tuple[str, int]:
    """Return ``(text, page_count)`` from PDF bytes via pypdf.

    ``pypdf`` is in the V1 dep set; if a future caller needs an
    alternative, swap here. Intentionally lazy-imported so tests that
    don't read PDFs don't pay the import cost.
    """
    from io import BytesIO

    import pypdf

    reader = pypdf.PdfReader(BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    return ("\n\n".join(pages), len(pages))


async def _check_size_or_raise(
    *,
    client: httpx.AsyncClient,
    file_ref: FileRef,
    token: str,
) -> int:
    """GET /items/{id} for ``size``. Raises ``FileTooLargeError`` if over the cap."""
    if file_ref.size_bytes is not None:
        size = file_ref.size_bytes
    else:
        meta_url = (
            f"{GRAPH_V1_HOST}/drives/{file_ref.drive_id}/items/{file_ref.item_id}?$select=size"
        )
        resp = await client.get(meta_url, headers=_bearer(token))
        if resp.status_code != 200:
            _raise_for_files_error(
                resp,
                target=f"{file_ref.drive_id}:{file_ref.item_id}",
                scope="Files.Read",
            )
        size = int(resp.json().get("size") or 0)
    cap = _max_pdf_bytes()
    if size > cap:
        raise FileTooLargeError(size, cap)
    return size


async def read_file(
    file_ref: FileRef,
    *,
    as_format: ReadFormat = "auto",
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FileContent:
    """Read a file's contents as text.

    Format policy (eng-review A2: ``file_ref`` carries ``site_id`` →
    one denylist check, no re-resolve):

    - ``.md`` / ``.txt`` / ``.html`` / ``.htm`` → fetch raw, decode, return text
    - ``.docx`` → ``GET /content?format=pdf``, extract via ``pypdf``
    - ``.pdf`` → fetch raw, extract via ``pypdf`` (size-checked first, P1)
    - ``.xlsx`` / ``.xlsm`` → reject (use ``read_workbook_range``)
    - ``.xls`` → reject (unsupported by Graph; convert to ``.xlsx`` first)
    - ``.pptx`` / ``.ppt`` → reject (paste content into chat instead)
    - everything else → reject

    Raises ``FileTooLargeError`` if the file exceeds
    ``ENTRABOT_FILES_MAX_PDF_BYTES`` (default 50 MiB) — checked
    *before* the body download. Raises ``SiteNotAllowedError`` if
    ``file_ref.site_id`` is in the operator denylist.
    """
    _check_site_allowed(file_ref.site_id)

    ext = _extension(file_ref.name)
    resource = f"{file_ref.drive_id}:{file_ref.item_id}"

    if ext in _WORKBOOK_EXTENSIONS:
        raise UnsupportedReadFormatError(
            ext,
            "Use list_workbook_worksheets and read_workbook_range for Excel workbooks.",
        )
    if ext == ".xls":
        raise UnsupportedReadFormatError(ext, _XLS_HINT)
    if ext in _PPT_EXTENSIONS:
        raise UnsupportedReadFormatError(
            ext,
            "PowerPoint reading is not supported in V1; ask the user "
            "to paste slide content into chat.",
        )
    if ext not in _RAW_TEXT_EXTENSIONS and ext not in {".pdf", ".docx"}:
        raise UnsupportedReadFormatError(
            ext or "(no extension)",
            "Only .md/.txt/.html, .pdf, and .docx are supported in V1.",
        )

    async with (
        _audit_graph_call(
            "read_file",
            resource,
            metadata={"name": file_ref.name, "extension": ext, "as_format": as_format},
        ),
        _client(transport, allow_5xx_retry=True) as client,
    ):
        page_count: int | None = None

        if ext in _RAW_TEXT_EXTENSIONS:
            content_url = (
                f"{GRAPH_V1_HOST}/drives/{file_ref.drive_id}/items/{file_ref.item_id}/content"
            )
            resp = await client.get(content_url, headers=_bearer(token), follow_redirects=True)
            if resp.status_code != 200:
                _raise_for_files_error(resp, target=resource, scope="Files.Read")
            # Graph answers with a 302 to a pre-authenticated download URL. httpx doesn't
            # follow redirects unless asked, and drops the Authorization header when it
            # follows one to another host, so the Graph token never reaches the download.
            text = resp.content.decode("utf-8", errors="replace")

        elif ext == ".pdf":
            # P1: refuse to download PDFs over the size cap.
            await _check_size_or_raise(client=client, file_ref=file_ref, token=token)
            content_url = (
                f"{GRAPH_V1_HOST}/drives/{file_ref.drive_id}/items/{file_ref.item_id}/content"
            )
            resp = await client.get(content_url, headers=_bearer(token), follow_redirects=True)
            if resp.status_code != 200:
                _raise_for_files_error(resp, target=resource, scope="Files.Read")
            text, page_count = _extract_pdf_text(resp.content)

        else:  # .docx via PDF conversion
            content_url = (
                f"{GRAPH_V1_HOST}/drives/{file_ref.drive_id}"
                f"/items/{file_ref.item_id}/content?format=pdf"
            )
            resp = await client.get(content_url, headers=_bearer(token), follow_redirects=True)
            if resp.status_code != 200:
                _raise_for_files_error(resp, target=resource, scope="Files.Read")
            pdf_bytes = resp.content
            cap = _max_pdf_bytes()
            if len(pdf_bytes) > cap:
                raise FileTooLargeError(len(pdf_bytes), cap)
            text, page_count = _extract_pdf_text(pdf_bytes)

        text, truncated = truncate_utf8(text, max_bytes=max_text_bytes())

        # XPIA envelope: file bodies are model-facing external content;
        # wrap AFTER truncation so the size cap operates on real content
        # and the model always sees the same envelope shape regardless
        # of format.
        from entrabot.security.xpia import wrap_external

        wrapped = wrap_external(text, source=_wrap_source(file_ref), sender=None)

        return FileContent(
            drive_id=file_ref.drive_id,
            item_id=file_ref.item_id,
            name=file_ref.name,
            mime_type=file_ref.mime_type,
            text=wrapped,
            page_count=page_count,
            truncated=truncated,
        )


# ───────────────────────────────────────────────────────────────────────
# Excel — list_workbook_worksheets, read_workbook_range
# ───────────────────────────────────────────────────────────────────────


_A1_RE = re.compile(
    r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})(?::\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6}))?"
)
_ADDRESS_HINT = (
    "address must be one cell or a bounded top-left:bottom-right range such as "
    "A1 or A1:D4, within XFD1048576, with no sheet name"
)


def _parse_workbook_address(address: str) -> tuple[str, int]:
    """Return ``(normalized_address, cell_count)``, or raise without a Graph call.

    Unbounded ranges are refused because Graph returns ``null`` cell data for
    them, and sheet-qualified ones because the worksheet is its own argument.
    """
    match = _A1_RE.fullmatch(address)
    if match is None:
        raise InvalidWorkbookRangeError(_ADDRESS_HINT)
    start_col, start_row, end_col, end_row = match.groups()
    end_col = end_col or start_col
    end_row = end_row or start_row
    first_col, last_col = column_number(start_col), column_number(end_col)
    first_row, last_row = int(start_row), int(end_row)
    if (
        last_col > MAX_WORKBOOK_COLUMN
        or first_col > MAX_WORKBOOK_COLUMN
        or last_row > MAX_WORKBOOK_ROW
        or first_row > MAX_WORKBOOK_ROW
        or last_col < first_col
        or last_row < first_row
    ):
        raise InvalidWorkbookRangeError(_ADDRESS_HINT)
    start = f"{start_col.upper()}{first_row}"
    end = f"{end_col.upper()}{last_row}"
    normalized = start if start == end else f"{start}:{end}"
    return normalized, (last_col - first_col + 1) * (last_row - first_row + 1)


def _worksheet_url(file_ref: FileRef, worksheet: str) -> str:
    """Build the worksheet URL, or raise without a Graph call.

    The name is an OData string key: quotes are doubled first, then the whole
    value is percent-encoded so nothing in it can alter the URL path.
    """
    if not is_valid_worksheet_name(worksheet):
        raise InvalidWorkbookRangeError(
            "worksheet must be an Excel worksheet name from list_workbook_worksheets"
        )
    key = quote(worksheet.replace("'", "''"), safe="")
    item_url = _graph_item_url(file_ref.drive_id, file_ref.item_id)
    return f"{item_url}/workbook/worksheets('{key}')"


def _check_workbook_readable(file_ref: FileRef) -> None:
    """Local checks shared by the Excel tools; no Graph call."""
    _check_site_allowed(file_ref.site_id)
    ext = _extension(file_ref.name)
    if ext == ".xls":
        raise UnsupportedReadFormatError(ext, _XLS_HINT)
    if ext not in _WORKBOOK_EXTENSIONS:
        # A fixed label: the suffix is file-authored, and this error reaches the
        # model outside the XPIA envelope.
        raise UnsupportedReadFormatError(
            "non-workbook",
            "The workbook tools only read .xlsx and .xlsm files.",
        )
    if file_ref.kind == "onedrive_personal":
        raise UnsupportedReadFormatError(
            ext,
            "Graph's Excel API doesn't support workbooks on consumer OneDrive; "
            "it needs OneDrive for Business or SharePoint.",
        )


def _json_object(resp: httpx.Response) -> dict[str, Any]:
    """Parse a 2xx Graph body, failing closed on anything but a JSON object."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise GraphFilesError(resp.status_code, "malformed workbook response: not a JSON object")
    return body


def _range_dimensions(resp: httpx.Response, body: dict[str, Any]) -> tuple[int, int]:
    rows, columns = body.get("rowCount"), body.get("columnCount")
    if not isinstance(rows, int) or not isinstance(columns, int):
        raise GraphFilesError(
            resp.status_code, "malformed workbook response: missing rowCount/columnCount"
        )
    return rows, columns


def _probed_range(resp: httpx.Response, body: dict[str, Any]) -> tuple[str, int]:
    """Return the bounded range and cell count from a used-range probe.

    Excel allows ``!`` in a sheet name, so the range follows the last one. The
    error names no Graph-supplied value, because the address holds the
    file-authored sheet name.
    """
    address = body.get("address")
    if isinstance(address, str):
        _sheet, separator, reference = address.rpartition("!")
        if separator:
            try:
                return _parse_workbook_address(reference)
            except InvalidWorkbookRangeError:
                pass
    raise GraphFilesError(resp.status_code, "malformed workbook response: unusable range address")


def _worksheet_row(row: Any, *, status: int) -> dict[str, Any]:
    """Return one worksheet's fields, failing closed on an unexpected shape.

    The error names no Graph-supplied value, because those are file-authored.
    """
    if isinstance(row, dict):
        name, position, visibility = (row.get(key) for key in ("name", "position", "visibility"))
        if (
            isinstance(name, str)
            and isinstance(position, int)
            and not isinstance(position, bool)
            and isinstance(visibility, str)
        ):
            return {"name": name, "position": position, "visibility": visibility}
    raise GraphFilesError(status, "malformed workbook response: unexpected worksheet entry")


async def list_workbook_worksheets(
    file_ref: FileRef,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> WorkbookWorksheets:
    """List a workbook's worksheets, including hidden ones.

    Worksheet names are file-authored, so they are returned only inside the
    XPIA envelope. Raises ``UnsupportedReadFormatError``, or
    ``SiteNotAllowedError`` for a listed ``file_ref.site_id``, before any Graph
    call. With a denylist configured, the item's real site is then checked
    through Graph before the workbook is read.
    """
    _check_workbook_readable(file_ref)
    item_url = _graph_item_url(file_ref.drive_id, file_ref.item_id)
    resource = f"{file_ref.drive_id}:{file_ref.item_id}"

    async with (
        _audit_graph_call(
            "list_workbook_worksheets",
            resource,
            metadata={"name": file_ref.name, "extension": _extension(file_ref.name)},
        ),
        _client(transport, allow_5xx_retry=True) as client,
    ):
        await _enforce_item_site(
            client, drive_id=file_ref.drive_id, item_id=file_ref.item_id, token=token
        )
        resp = await client.get(
            f"{item_url}/workbook/worksheets?$select=name,position,visibility",
            headers=_bearer(token),
        )
        if resp.status_code != 200:
            _raise_for_files_error(resp, target=resource, scope="Files.Read")
        rows = _json_object(resp).get("value")
        if not isinstance(rows, list):
            raise GraphFilesError(
                resp.status_code, "malformed workbook response: value is not a list"
            )
        worksheets = [_worksheet_row(row, status=resp.status_code) for row in rows]
        from entrabot.security.xpia import dumps_for_envelope, wrap_external

        text, truncated = truncate_utf8(
            dumps_for_envelope({"worksheets": worksheets}),
            max_bytes=max_text_bytes(),
        )

        return WorkbookWorksheets(
            drive_id=file_ref.drive_id,
            item_id=file_ref.item_id,
            name=file_ref.name,
            text=wrap_external(text, source=_wrap_source(file_ref), sender=None),
            worksheet_count=len(worksheets),
            truncated=truncated,
        )


async def read_workbook_range(
    file_ref: FileRef,
    worksheet: str,
    address: str | None = None,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> WorkbookRange:
    """Read one bounded range of a worksheet.

    With ``address=None`` the worksheet's used range is read, but only after a
    first request for its dimensions, so an oversized sheet is refused without
    its cells being fetched. The cells then come from the exact range that was
    checked, so an edit between the two requests can't exceed the cap. In the
    returned body, ``values`` holds raw values,
    ``text`` the displayed strings, and ``formulas`` the source formulas.

    Raises ``InvalidWorkbookRangeError``, ``WorkbookRangeTooLargeError`` (for
    an explicit address), ``UnsupportedReadFormatError``, or
    ``SiteNotAllowedError`` for a listed ``file_ref.site_id``, before any Graph
    call. With a denylist configured, the item's real site is then checked
    through Graph before any cells are read.
    """
    _check_workbook_readable(file_ref)
    worksheet_url = _worksheet_url(file_ref, worksheet)
    max_cells = _max_workbook_cells()

    if address is None:
        normalized = "usedRange"
        range_url = f"{worksheet_url}/usedRange(valuesOnly=true)"
    else:
        normalized, cell_count = _parse_workbook_address(address)
        if cell_count > max_cells:
            raise WorkbookRangeTooLargeError(cell_count, max_cells)
        range_url = f"{worksheet_url}/range(address='{normalized}')"

    resource = f"{file_ref.drive_id}:{file_ref.item_id}"
    # A 404 here is as likely to be a mistyped worksheet as a missing file.
    not_found_target = f"{resource} (the file, or that worksheet in it)"

    async with (
        _audit_graph_call(
            "read_workbook_range",
            resource,
            # No worksheet name and no cell data: both are file-authored.
            metadata={
                "name": file_ref.name,
                "extension": _extension(file_ref.name),
                "address": normalized,
            },
        ),
        _client(transport, allow_5xx_retry=True) as client,
    ):
        await _enforce_item_site(
            client, drive_id=file_ref.drive_id, item_id=file_ref.item_id, token=token
        )
        if address is None:
            size_resp = await client.get(
                f"{range_url}?$select=address,rowCount,columnCount",
                headers=_bearer(token),
            )
            if size_resp.status_code != 200:
                _raise_for_files_error(size_resp, target=not_found_target, scope="Files.Read")
            size_body = _json_object(size_resp)
            rows, columns = _range_dimensions(size_resp, size_body)
            if rows * columns > max_cells:
                raise WorkbookRangeTooLargeError(rows * columns, max_cells)
            probed, cell_count = _probed_range(size_resp, size_body)
            if cell_count > max_cells:
                raise WorkbookRangeTooLargeError(cell_count, max_cells)
            range_url = f"{worksheet_url}/range(address='{probed}')"

        resp = await client.get(
            f"{range_url}?$select=address,rowCount,columnCount,values,text,formulas",
            headers=_bearer(token),
        )
        if resp.status_code != 200:
            _raise_for_files_error(resp, target=not_found_target, scope="Files.Read")
        body = _json_object(resp)
        row_count, column_count = _range_dimensions(resp, body)

        from entrabot.security.xpia import dumps_for_envelope, wrap_external

        text, truncated = truncate_utf8(
            dumps_for_envelope(
                {
                    "worksheet": worksheet,
                    "address": body.get("address"),
                    "values": body.get("values"),
                    "text": body.get("text"),
                    "formulas": body.get("formulas"),
                }
            ),
            max_bytes=max_text_bytes(),
        )

        return WorkbookRange(
            drive_id=file_ref.drive_id,
            item_id=file_ref.item_id,
            name=file_ref.name,
            text=wrap_external(text, source=_wrap_source(file_ref), sender=None),
            row_count=row_count,
            column_count=column_count,
            truncated=truncated,
        )


# ───────────────────────────────────────────────────────────────────────
# Tool 4 — add_file_comment
# ───────────────────────────────────────────────────────────────────────


_COMMENT_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".docx", ".xlsx"})


def _check_comment_target_allowed(file_ref: FileRef) -> None:
    """Apply comment-tool guards: site allowlist, format, kind, folder.

    Raises:
        SiteNotAllowedError: site is in the operator denylist
        UnsupportedCommentFormatError: extension, kind, or driveItem type
            does not support comments

    Rejected kinds:
    - ``onedrive_personal`` — Microsoft does not GA personal-OneDrive
      comments on any surface.
    - ``onedrive_business`` — beta ``/drives/{id}/items/{id}/comments``
      returns ``404 itemNotFound`` on MySite drives (POST and GET
      both); only real SharePoint team sites work. Verified live
      2026-05-04 against the agent's own ODB doc.
    """
    _check_site_allowed(file_ref.site_id)

    if (file_ref.mime_type or "").lower() in (
        "folder",
        "application/vnd.microsoft.graph.folder",
    ):
        raise UnsupportedCommentFormatError("cannot comment on a folder driveItem")

    ext = _extension(file_ref.name)
    if ext not in _COMMENT_SUPPORTED_EXTENSIONS:
        raise UnsupportedCommentFormatError(
            f"file extension {ext or '(none)'} does not support comments — "
            "only .docx and .xlsx files can receive document comments"
        )

    if file_ref.kind == "onedrive_personal":
        raise UnsupportedCommentFormatError(
            "comments on personal OneDrive files are not GA in Graph; "
            "ask the user to share the file from a SharePoint team site"
        )

    if file_ref.kind == "onedrive_business":
        raise UnsupportedCommentFormatError(
            "comments on OneDrive-for-Business (MySite) files are not "
            "supported by the Graph beta /comments endpoint — it returns "
            "404 itemNotFound on POST and GET. Move the file to a "
            "SharePoint team site, or share it from one."
        )


async def add_file_comment(
    file_ref: FileRef,
    content: str,
    *,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> CommentResult:
    """Add a document comment through the legacy Graph beta endpoint; for Word UI
    comments and replies, use the Agent 365 Work IQ Word tools
    (`read_word_document`, `add_word_comment`, `reply_to_word_comment`).

    This tool is retained for compatibility with the existing Files surface.
    It is NOT the production path for Word UI comments. Use the Agent 365
    Work IQ Word tools (`read_word_document`, `add_word_comment`,
    `reply_to_word_comment`) for Word document comments and replies.

    Files-only after eng-review A1 — there is no chat-reply leg here.
    The model orchestrates the chat reply via ``send_teams_message``.

    Reject conditions (eng-review A5, raise ``UnsupportedCommentFormatError``):

    - File extension not in ``{.docx, .xlsx}`` (rejects .pptx, .pdf, .md)
    - ``file_ref.kind == "onedrive_personal"`` (Microsoft does not GA
      personal-OneDrive comments)
    - ``file_ref.mime_type`` indicates a folder

    Legacy endpoint:
    ``POST /beta/drives/{drive-id}/items/{item-id}/comments``
    """
    if not content or not isinstance(content, str):
        raise UnsupportedCommentFormatError("content is empty or non-string")

    _check_comment_target_allowed(file_ref)
    ext = _extension(file_ref.name)

    resource = f"{file_ref.drive_id}:{file_ref.item_id}"
    request_url = f"{GRAPH_BETA_HOST}/drives/{file_ref.drive_id}/items/{file_ref.item_id}/comments"
    payload = {"content": {"contentType": "text", "content": content}}

    async with _audit_graph_call(
        "add_file_comment",
        resource,
        metadata={"extension": ext, "kind": file_ref.kind, "site_id": file_ref.site_id},
    ):
        async with _client(transport, allow_5xx_retry=False) as client:
            resp = await client.post(
                request_url,
                json=payload,
                headers={**_bearer(token), "Content-Type": "application/json"},
            )

        if resp.status_code not in (200, 201):
            _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

        body = resp.json()
        comment_content = (body.get("content") or {}).get("content") or content
        return CommentResult(
            comment_id=str(body.get("id") or ""),
            content=str(comment_content),
            web_url=body.get("webUrl"),
        )


# ───────────────────────────────────────────────────────────────────────
# PR2: Author / Upload / Share Tools
# ───────────────────────────────────────────────────────────────────────


# Implementation template for write_text_file


async def write_text_file(
    target: OneDriveTarget | SharePointTarget,
    file_name: str,
    content: str,
    conflict_behavior: ConflictBehavior = "fail",
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FileRef:
    """Write text to a file (create or update per conflict_behavior).

    Args:
        target: OneDrive or SharePoint upload target
        file_name: Name of file to create/overwrite
        content: Text content to write
        conflict_behavior: rename / replace / fail
        token: Optional pre-fetched token; else refreshed
        transport: Optional test transport

    Returns:
        FileRef to the written file

    Raises:
        SiteNotAllowedError: Site on operator denylist
        GraphFilesError: 403 Forbidden, 5xx, or other Graph errors
    """
    if not token:
        raise ValueError("token is required")

    # For SharePoint, check site allowed
    if isinstance(target, SharePointTarget):
        _check_site_allowed(target.site_id)
        drive_id = target.drive_id
        site_id = target.site_id
    else:
        drive_id = None  # Fetch from /me/drive
        site_id = None

    # Resource identifier for audit
    resource = f"{drive_id or 'me/drive'}:{target.folder_path}/{file_name}"

    url = _build_upload_url(target, file_name, conflict_behavior=conflict_behavior)

    async with _audit_graph_call(
        "write_text_file",
        resource,
        metadata={
            "file_name": file_name,
            "conflict_behavior": conflict_behavior,
            "site_id": site_id,
        },
    ):
        async with _client(transport, allow_5xx_retry=False) as client:
            # Write text content as UTF-8 bytes
            resp = await client.put(
                url,
                content=content.encode("utf-8"),
                headers=_bearer(token),
            )

        if resp.status_code not in (200, 201):
            _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

        body = resp.json()
        return FileRef(
            drive_id=str(body.get("parentReference", {}).get("driveId") or ""),
            item_id=str(body.get("id") or ""),
            name=str(body.get("name") or file_name),
            mime_type=str(body.get("file", {}).get("mimeType") or "text/plain"),
            kind="sharepoint" if site_id else "onedrive_business",
            site_id=site_id,
            web_url=body.get("webUrl"),
            size_bytes=int(body.get("size") or 0),
        )


async def upload_file(
    target: OneDriveTarget | SharePointTarget,
    file_name: str,
    content_bytes: bytes,
    conflict_behavior: ConflictBehavior = "fail",
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FileRef:
    """Upload binary file with automatic chunking for large files.

    Args:
        target: OneDrive or SharePoint upload target
        file_name: Name of file to create/upload
        content_bytes: File content bytes
        conflict_behavior: rename / replace / fail
        token: Optional pre-fetched token; else refreshed
        transport: Optional test transport

    Returns:
        FileRef to the uploaded file

    Raises:
        SiteNotAllowedError: Site on operator denylist
        GraphFilesError: 403 Forbidden, 429 throttle, 5xx, or other errors
    """
    if not token:
        raise ValueError("token is required")

    # Check site allowed (SharePoint only)
    if isinstance(target, SharePointTarget):
        _check_site_allowed(target.site_id)
        drive_id = target.drive_id
        site_id = target.site_id
    else:
        drive_id = None
        site_id = None

    resource = f"{drive_id or 'me/drive'}:{target.folder_path}/{file_name}"

    # Decide single-PUT vs chunked based on file size
    CHUNK_SIZE = 5 * 1024 * 1024  # 5 MiB per chunk
    use_chunked = len(content_bytes) >= CHUNK_SIZE

    if not use_chunked:
        url = _build_upload_url(target, file_name, conflict_behavior=conflict_behavior)

        async with _audit_graph_call(
            "upload_file",
            resource,
            metadata={
                "file_name": file_name,
                "conflict_behavior": conflict_behavior,
                "site_id": site_id,
                "size_bytes": len(content_bytes),
            },
        ):
            async with _client(transport, allow_5xx_retry=False) as client:
                resp = await client.put(
                    url,
                    content=content_bytes,
                    headers=_bearer(token),
                )

            if resp.status_code not in (200, 201):
                _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

            body = resp.json()
            return FileRef(
                drive_id=str(body.get("parentReference", {}).get("driveId") or ""),
                item_id=str(body.get("id") or ""),
                name=str(body.get("name") or file_name),
                mime_type=str(body.get("file", {}).get("mimeType") or "application/octet-stream"),
                kind="sharepoint" if site_id else "onedrive_business",
                site_id=site_id,
                web_url=body.get("webUrl"),
                size_bytes=int(body.get("size") or len(content_bytes)),
            )
    else:
        # Large file: createUploadSession + chunked upload
        return await _upload_chunked_session(
            target=target,
            file_name=file_name,
            content_bytes=content_bytes,
            conflict_behavior=conflict_behavior,
            token=token,
            transport=transport,
            resource=resource,
            site_id=site_id,
        )


async def _upload_chunked_session(
    target: OneDriveTarget | SharePointTarget,
    file_name: str,
    content_bytes: bytes,
    conflict_behavior: ConflictBehavior,
    token: str,
    transport: httpx.AsyncBaseTransport | None,
    resource: str,
    site_id: str | None,
) -> FileRef:
    """Chunked upload via createUploadSession + resumable PUT."""
    create_url = _build_upload_url(
        target,
        file_name,
        conflict_behavior=conflict_behavior,
        endpoint="createUploadSession",
    )

    payload = {
        "item": {
            "@microsoft.graph.conflictBehavior": conflict_behavior,
        }
    }

    async with _client(transport, allow_5xx_retry=False) as client:
        resp = await client.post(
            create_url,
            json=payload,
            headers={**_bearer(token), "Content-Type": "application/json"},
        )

    if resp.status_code != 200:
        _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

    session_data = resp.json()
    upload_url = session_data.get("uploadUrl")
    if not upload_url:
        raise GraphFilesError(500, "No uploadUrl in createUploadSession response")

    # Upload chunks
    CHUNK_SIZE = 5 * 1024 * 1024
    total_bytes = len(content_bytes)

    async with _audit_graph_call(
        "upload_file",
        resource,
        metadata={
            "file_name": file_name,
            "size_bytes": total_bytes,
            "chunked": True,
        },
    ):
        offset = 0
        while offset < total_bytes:
            chunk_end = min(offset + CHUNK_SIZE, total_bytes)
            chunk = content_bytes[offset:chunk_end]
            is_last = chunk_end == total_bytes

            content_range = f"bytes {offset}-{chunk_end - 1}/{total_bytes}"

            retry_count = 0
            max_retries = 3

            while retry_count < max_retries:
                async with _client(transport, allow_5xx_retry=False) as client:
                    resp = await client.put(
                        upload_url,
                        content=chunk,
                        headers={
                            **_bearer(token),
                            "Content-Length": str(len(chunk)),
                            "Content-Range": content_range,
                        },
                    )

                # 200/201 (intermediate/final success)
                if resp.status_code in (200, 201):
                    if is_last:
                        body = resp.json()
                        return FileRef(
                            drive_id=str(body.get("parentReference", {}).get("driveId") or ""),
                            item_id=str(body.get("id") or ""),
                            name=str(body.get("name") or file_name),
                            mime_type=str(
                                body.get("file", {}).get("mimeType") or "application/octet-stream"
                            ),
                            kind="sharepoint" if site_id else "onedrive_business",
                            site_id=site_id,
                            web_url=body.get("webUrl"),
                            size_bytes=int(body.get("size") or total_bytes),
                        )
                    else:
                        # Intermediate chunk accepted; move to next
                        offset = chunk_end
                        break

                # 5xx or 429: retry with exponential backoff
                elif resp.status_code in (503, 504, 502, 429):
                    retry_count += 1
                    if retry_count >= max_retries:
                        _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")
                    # Exponential backoff: 1s, 2s, 4s
                    import asyncio

                    await asyncio.sleep(2 ** (retry_count - 1))
                    continue

                # Other errors: fail immediately
                else:
                    _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

        # Should never reach here
        raise GraphFilesError(500, "Upload loop exited without final response")


async def _get_sponsor_records() -> list[Any]:
    """Fetch the Agent Identity sponsor records (with user_id + emails).

    Two-stage strategy (mirrors the email-allowlist logic from before
    the 2026-04-30 share_file gate inversion):

    **Stage 1:** ``fetch_agent_identity_sponsors`` enumerates sponsor
    user IDs via the Agent Identity FIC token, then enriches each via
    ``/users/{id}`` using the Agent User token. Needs ``User.ReadBasic.All``
    delegated.

    **Stage 2:** When the enrichment hop returns 403 because the scope
    wasn't granted, sponsors come back with only ``user_id`` and empty
    email identifiers. We patch the returned sponsor records by scanning
    chat members of all watched chats — any chat member whose ``user_id``
    matches a sponsor's ``user_id`` contributes their email back to the
    sponsor record.

    Returns the full sponsor records (not just emails) because
    ``share_file`` now needs to match by ``user_id`` for the chat
    membership check, in addition to email-based authorization.
    """
    import asyncio
    import logging

    from entrabot.config import get_config
    from entrabot.identity.sponsors import (
        AgentIdentitySponsor,
        fetch_agent_identity_sponsors,
        fetch_watched_chat_members,
    )
    from entrabot.tools.teams import acquire_agent_user_token

    config = get_config()
    sponsors: list[AgentIdentitySponsor] = await asyncio.to_thread(
        fetch_agent_identity_sponsors,
        config,
        user_token_provider=acquire_agent_user_token,
    )

    unenriched_user_ids = {
        s.user_id.lower()
        for s in sponsors
        if s.user_id and not s.email_identifiers()
    }
    if unenriched_user_ids:
        try:
            members = await asyncio.to_thread(fetch_watched_chat_members, config)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "chat-members sponsor email fallback failed: %s", exc
            )
            members = []

        member_email_by_user_id: dict[str, str] = {}
        for member in members:
            mid = (member.get("user_id") or "").strip().lower()
            email = (member.get("email") or "").strip().lower()
            if mid and email and mid in unenriched_user_ids:
                member_email_by_user_id[mid] = email

        # Patch each unenriched sponsor with the chat-members email by
        # rebuilding the dataclass with ``other_mails`` populated.
        if member_email_by_user_id:
            patched: list[AgentIdentitySponsor] = []
            for sponsor in sponsors:
                key = sponsor.user_id.lower()
                fallback_email = member_email_by_user_id.get(key)
                if fallback_email and not sponsor.email_identifiers():
                    patched.append(
                        AgentIdentitySponsor(
                            user_id=sponsor.user_id,
                            user_principal_name=sponsor.user_principal_name,
                            mail=sponsor.mail or fallback_email,
                            other_mails=tuple(
                                sorted(set(sponsor.other_mails) | {fallback_email})
                            ),
                            proxy_addresses=sponsor.proxy_addresses,
                            federated_emails=sponsor.federated_emails,
                        )
                    )
                else:
                    patched.append(sponsor)
            sponsors = patched

    return sponsors


async def _get_sponsor_allowlist() -> set[str]:
    """Return the union of all email-shaped identifiers across sponsors.

    Retained for back-compat with existing callers and tests. Internally
    delegates to ``_get_sponsor_records``.
    """
    sponsors = await _get_sponsor_records()
    canonical: set[str] = set()
    for sponsor in sponsors:
        canonical.update(sponsor.email_identifiers())
    return canonical


async def _authorize_file_sharing(requester_email: str, chat_id: str, audit_metadata: dict) -> None:
    """Check the sponsor, active channel and membership for both sharing operations."""
    # Gate 1: requester must be in the static sponsor allowlist.
    sponsors = await _get_sponsor_records()
    requester_lower = requester_email.strip().lower()
    matched_sponsor = next(
        (
            s
            for s in sponsors
            if any(email.lower() == requester_lower for email in s.email_identifiers())
        ),
        None,
    )
    if matched_sponsor is None or not matched_sponsor.user_id:
        raise RequesterNotSponsorError(requester=requester_email)

    # Gate 3 (authorization fix): matched sponsor must be actively engaged in
    # the cited chat — the server must have successfully pushed a
    # recent (within TTL) inbound message from this sponsor in this
    # chat. Defends Chain A confused-deputy: attacker in chat A
    # cannot get the agent to share a file in chat B's authority
    # context even when the sponsor is a genuine member of B.
    # See engineering-history/research/hard-won-learnings.md Learning #67.
    from entrabot.identity.active_channel import get_bindings

    binding = get_bindings().lookup(matched_sponsor.user_id)
    if binding is None:
        raise NoActiveSponsorChannelError(
            sponsor_user_id=matched_sponsor.user_id,
            chat_id=chat_id,
        )
    # Surface the bound chat in the audit metadata for forensic
    # visibility on the success path. (Failure path: the raised
    # exception's repr already includes both chat_ids.)
    audit_metadata["bound_chat_id"] = binding.chat_id
    if binding.chat_id != chat_id:
        raise SponsorChannelMismatchError(
            sponsor_user_id=matched_sponsor.user_id,
            supplied_chat_id=chat_id,
            bound_chat_id=binding.chat_id,
        )

    # Gate 2 (defense-in-depth): matched sponsor must be a member of the cited chat.
    import asyncio

    from entrabot.config import get_config
    from entrabot.identity.sponsors import fetch_chat_members

    members = await asyncio.to_thread(fetch_chat_members, get_config(), chat_id)
    matched_user_id = matched_sponsor.user_id.lower()
    if not any((m.get("user_id") or "").strip().lower() == matched_user_id for m in members):
        raise RequesterNotInChatError(requester=requester_email, chat_id=chat_id)


async def share_file(
    file_ref: FileRef,
    recipient_email: str,
    *,
    requester_email: str,
    chat_id: str,
    role: ShareRole = "read",
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SharePermission:
    """Share a file. The REQUESTER is sponsor-gated; the recipient is not.

    Authorization model (2026-04-30 inverted gate):
    Only Agent Identity sponsors are authorized to direct the agent to
    share files. A sponsor may share with anyone they choose. The
    recipient is passed straight through to Graph ``/invite``.

    Three checks are enforced before the Graph call:

    1. **Requester is a sponsor.** ``requester_email`` is matched
       against the static sponsor allowlist (Entra-configured sponsors
       on the Agent Identity object). All email forms are accepted —
       UPN, mail, otherMails, proxyAddresses, federated identities, and
       decoded B2B EXT UPN home addresses.

    2. **Requester's active channel binding matches ``chat_id``.** The
       matched sponsor's ``user_id`` must have a live active-channel
       binding, and that binding's ``chat_id`` must equal the supplied
       ``chat_id``. This defends against a confused-deputy attack where
       an attacker in one chat gets the agent to act with a sponsor's
       authority in a different chat that sponsor is genuinely a member
       of.

    3. **Requester is a member of ``chat_id``.** The sponsor's
       ``user_id`` MUST appear in the chat's member list (defense in
       depth alongside the active-channel check above). This catches
       an LLM fabricating a sponsor email that doesn't match the
       conversation it's actually in. Both ``requester_email`` and
       ``chat_id`` are required parameters; the LLM cannot bypass the
       chat-context binding by omitting it.

    Args:
        file_ref: ``FileRef`` from ``resolve_file_url`` or ``read_file``.
        recipient_email: Address to share with (any address allowed —
            sponsors may share with non-sponsors).
        requester_email: Email of the human (sponsor) who asked the
            agent to share. Required. The LLM should derive this from
            the active conversation context — never use the agent's own
            address.
        chat_id: Teams chat ID that initiated this share request.
            Required. Used to verify the requester is genuinely in the
            conversation we're acting on.
        role: ``read`` or ``write``.
        token: Optional pre-fetched token; else refreshed.
        transport: Optional test transport for the Graph ``/invite``
            call. Sponsor-record fetching uses its own transport.

    Returns:
        ``SharePermission`` with ``permission_id`` and metadata.

    Raises:
        RequesterNotSponsorError: ``requester_email`` not in sponsor allowlist.
        NoActiveSponsorChannelError: matched sponsor has no active channel
            binding for any chat.
        SponsorChannelMismatchError: matched sponsor's active channel binding
            points at a different chat than the supplied ``chat_id``.
        RequesterNotInChatError: requester is a sponsor but not a member of ``chat_id``.
        SiteNotAllowedError: (SharePoint only) site on operator denylist.
        GraphFilesError: 403 Forbidden, 5xx, or other Graph errors.
    """
    if not token:
        raise ValueError("token is required")
    if not requester_email:
        raise ValueError("requester_email is required")
    if not chat_id:
        raise ValueError("chat_id is required")

    if file_ref.site_id:
        _check_site_allowed(file_ref.site_id)

    resource = f"{file_ref.drive_id}:{file_ref.item_id}"
    audit_metadata: dict = {
        "requester_email": requester_email,
        "chat_id": chat_id,
        "supplied_chat_id": chat_id,
        "bound_chat_id": "",
        "recipient_email": recipient_email,
        "role": role,
        "site_id": file_ref.site_id,
    }

    # Audit-first ordering: every share_file invocation — including
    # gate rejections — emits a pending + (success|failure) audit pair.
    # Before this refactor only Graph /invite failures were audited;
    # Gate 1 / Gate 2 rejections were security-invisible (audit-first prep).
    async with _audit_graph_call(
        "share_file",
        resource,
        metadata=audit_metadata,
    ):
        await _authorize_file_sharing(requester_email, chat_id, audit_metadata)

        request_url = f"{GRAPH_V1_HOST}/drives/{file_ref.drive_id}/items/{file_ref.item_id}/invite"

        payload = {
            "recipients": [
                {
                    "email": recipient_email,
                }
            ],
            "roles": [role],
            "requireSignIn": True,
            # sendInvitation=True is required for cross-MySite shares: without
            # it Graph creates the permission record but never registers the
            # recipient in the target SharePoint site's user list, so the
            # recipient gets a 500 "something went wrong" page when opening
            # the doc, and the share never surfaces in their Outlook /
            # OneDrive "shared with me" view (because no invitation email
            # is sent). Verified live 2026-05-04 against an agent-owned
            # ODB doc shared to a tenant user — without sendInvitation,
            # SP returned a "SharePoint Foundation" 500 server error;
            # with sendInvitation, the share appears and opens normally.
            "sendInvitation": True,
        }

        async with _client(transport, allow_5xx_retry=False) as client:
            resp = await client.post(
                request_url,
                json=payload,
                headers={**_bearer(token), "Content-Type": "application/json"},
            )

        if resp.status_code not in (200, 201):
            _raise_for_files_error(resp, target=resource, scope="Files.ReadWrite")

        body = resp.json()

        # POST /invite returns array of permission objects
        perms = body.get("value", [])
        if perms:
            perm = perms[0]
            return SharePermission(
                permission_id=str(perm.get("id") or ""),
                role=role,
                recipient_email=recipient_email,
                web_url=perm.get("webUrl"),
                expiration_at=perm.get("expirationDateTime"),
            )
        else:
            raise GraphFilesError(500, "No permission returned from invite endpoint")


async def unshare_file(
    drive_id: str,
    item_id: str,
    permission_id: str,
    *,
    requester_email: str,
    chat_id: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> UnshareResult:
    """Remove a single known sharing permission without enumerating other grants."""
    if not token or not requester_email.strip() or not chat_id.strip():
        return UnshareResult("failed", "InvalidInput")
    for value in (drive_id, item_id, permission_id):
        if not value or value in {".", ".."} or re.search(r"[\s/\\?#]", value):
            return UnshareResult("failed", "InvalidInput")

    metadata = {
        "permission_id": permission_id,
        "requester_email": requester_email,
        "chat_id": chat_id,
    }
    try:
        async with _audit_graph_call("unshare_file", f"{drive_id}:{item_id}", metadata=metadata):
            await _authorize_file_sharing(requester_email, chat_id, metadata)
            item = _graph_item_url(drive_id, item_id)
            async with _client(transport, allow_5xx_retry=False) as client:
                await _enforce_item_site(client, drive_id=drive_id, item_id=item_id, token=token)
                response = await client.delete(
                    f"{item}/permissions/{quote(permission_id, safe='')}", headers=_bearer(token)
                )
            if response.status_code == 401:
                raise TokenExpiredError("Agent User token expired during file revocation")
            if response.status_code not in (204, 404):
                raise GraphFilesError(response.status_code, "Permission removal failed")
            result = UnshareResult("revoked" if response.status_code == 204 else "already_absent")
            metadata["result"] = result.status
            return result
    except (
        RequesterNotSponsorError,
        NoActiveSponsorChannelError,
        SponsorChannelMismatchError,
        RequesterNotInChatError,
        SiteNotAllowedError,
    ):
        return UnshareResult("denied", "PermissionDenied")
    except GraphFilesError as exc:
        if exc.status_code == 403:
            return UnshareResult("denied", "PermissionDenied")
        if exc.status_code == 429:
            return UnshareResult("failed", "Throttled")
        return UnshareResult("failed", "GraphFilesError")
    except httpx.HTTPError:
        return UnshareResult("failed", "GraphFilesError")
    except TokenExpiredError:
        raise  # The MCP layer refreshes once, repeating the audit and all checks.
    except Exception:
        # Fail closed on audit or sponsor lookup errors. Never return their message.
        return UnshareResult("failed", "UnshareFailed")


__all__ = [
    "GRAPH_V1_HOST",
    "GRAPH_BETA_HOST",
    "DEFAULT_MAX_PDF_BYTES",
    "DEFAULT_MAX_TEXT_BYTES",
    "DEFAULT_MAX_WORKBOOK_CELLS",
    "OneDriveTarget",
    "SharePointTarget",
    "SharePermission",
    "UnshareResult",
    "FileRef",
    "FileSummary",
    "RecentFilesPage",
    "FileContent",
    "WorkbookWorksheets",
    "WorkbookRange",
    "CommentResult",
    "resolve_file_url",
    "list_recent_files",
    "read_file",
    "list_workbook_worksheets",
    "read_workbook_range",
    "add_file_comment",
    "write_text_file",
    "upload_file",
    "share_file",
    "unshare_file",
]
