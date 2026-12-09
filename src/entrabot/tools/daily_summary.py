"""Daily summary — 5pm PDT triage email of the day's agent activity.

Reads one UTC day of interactions from the interaction log, triages them
into three buckets, renders an HTML email, sends it to the sponsor via
Graph ``/me/sendMail``, and archives the rendered summary for future
reference.

Triage buckets (rule-based, deterministic — no LLM):
  - ``needs_you``: inbound entries without a same-thread reply from the
    agent (pending items the sponsor should know about).
  - ``handled``: outbound replies where the agent responded to an inbound
    on the same thread (one representative entry per thread).
  - ``heads_up``: agent-initiated outbound entries (no prior inbound on
    the thread — e.g. the agent reached out first).

A "thread" here is identified by ``(channel, counterparty)`` where the
counterparty is the Teams chat_id (for Teams channels) or the email
address (for email). For inbound Teams messages the chat_id lives in
``metadata.chat_id``; for outbound it's in ``recipient``.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from html import escape
from typing import TypedDict

from entrabot.storage.backend import get_backend

logger = logging.getLogger("entrabot.tools.daily_summary")

GRAPH_SENDMAIL_URL = "https://graph.microsoft.com/v1.0/me/sendMail"
PDT_OFFSET = timedelta(hours=7)  # UTC - 7 (DST-assumed; West Coast in April)

CLAIM_LEASE_SECONDS = 60 * 60


class PostSendAuditError(RuntimeError):
    """Graph accepted the send, but the success audit could not be persisted."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(f"Graph send accepted but success audit failed: {cause}")
        self.cause = cause


class SummaryBuckets(TypedDict):
    needs_you: list[dict]
    handled: list[dict]
    heads_up: list[dict]


# ---------------------------------------------------------------------------
# Triage
# ---------------------------------------------------------------------------
def _counterparty(entry: dict) -> str:
    """Identify the other party on a thread for grouping purposes."""
    channel = entry.get("channel", "")
    direction = entry.get("direction", "")
    if channel.startswith("teams"):
        if direction == "inbound":
            meta = entry.get("metadata") or {}
            return meta.get("chat_id") or entry.get("sender", "")
        return entry.get("recipient") or ""
    if direction == "inbound":
        return entry.get("sender", "")
    return entry.get("recipient") or ""


# Logged for the record, but not part of a conversation: reacting to a message doesn't
# answer it, so these never make a thread "handled" or a heads-up.
_REACTION_ACTIONS = frozenset({"add_teams_reaction", "remove_teams_reaction"})


def triage_interactions(entries: list[dict], *, agent_upn: str | None = None) -> SummaryBuckets:
    """Sort *entries* into needs_you / handled / heads_up buckets.

    When *agent_upn* is provided, inbound entries whose ``sender`` matches
    the agent's own UPN are dropped — they're Sent-Items self-echoes that
    leaked into the log and would otherwise pollute Needs-you.

    Reaction entries are left out: a reaction is not a reply.
    """
    self_upn = (agent_upn or "").lower()
    threads: dict[tuple, list[dict]] = {}
    for e in entries:
        if e.get("action") in _REACTION_ACTIONS:
            continue
        if (
            self_upn
            and e.get("direction") == "inbound"
            and (e.get("sender") or "").lower() == self_upn
        ):
            continue
        key = (e.get("channel", ""), _counterparty(e))
        threads.setdefault(key, []).append(e)

    needs_you: list[dict] = []
    handled: list[dict] = []
    heads_up: list[dict] = []

    for thread in threads.values():
        thread_sorted = sorted(thread, key=lambda x: x.get("ts", ""))
        inbounds = [e for e in thread_sorted if e.get("direction") == "inbound"]
        outbounds = [e for e in thread_sorted if e.get("direction") == "outbound"]

        if outbounds and inbounds:
            handled.append(outbounds[-1])
            last_out_ts = outbounds[-1].get("ts", "")
            unanswered = [ib for ib in inbounds if ib.get("ts", "") > last_out_ts]
            if unanswered:
                needs_you.append(unanswered[-1])
        elif outbounds:
            heads_up.append(outbounds[-1])
        elif inbounds:
            needs_you.append(inbounds[-1])

    return {"needs_you": needs_you, "handled": handled, "heads_up": heads_up}


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------
_EMPTY_PLACEHOLDER = "—"


def _render_entry_li(entry: dict) -> str:
    who = entry.get("sender") or entry.get("recipient") or "?"
    channel = entry.get("channel", "")
    summary = entry.get("summary", "")
    ts = entry.get("ts", "")
    ts_short = ts[11:16] if len(ts) >= 16 else ts
    return (
        f"<li><strong>{escape(who)}</strong> "
        f"<em>({escape(channel)} · {escape(ts_short)})</em><br>"
        f"{escape(summary)}</li>"
    )


def _render_bucket(title: str, entries: list[dict], *, emoji: str) -> str:
    if not entries:
        body = f"<p style='color:#888;margin:4px 0 16px'>{_EMPTY_PLACEHOLDER}</p>"
    else:
        items = "\n".join(_render_entry_li(e) for e in entries)
        body = f"<ul style='margin:4px 0 16px'>{items}</ul>"
    return f"<h2 style='margin:20px 0 4px'>{emoji} {escape(title)}</h2>\n{body}"


_CALIBRATION_FOOTER = """
<hr style='margin-top:24px'>
<p style='color:#666;font-size:12px'>
  <strong>Calibrate me.</strong> Reply to this email with:
  <em>more detail</em>, <em>less</em>, or <em>rebucket X as Y</em>
  and I'll adjust how I triage tomorrow. This summary is feedback-driven.
</p>
"""


def render_summary_html(buckets: SummaryBuckets, *, day: str) -> str:
    """Render the triage buckets as a self-contained HTML email body."""
    needs_you = _render_bucket("Needs you", buckets["needs_you"], emoji="🎯")
    handled = _render_bucket("Handled", buckets["handled"], emoji="✅")
    heads_up = _render_bucket("Heads-up", buckets["heads_up"], emoji="👀")

    return (
        f"<div style='font-family:-apple-system,Segoe UI,sans-serif;max-width:640px'>"
        f"<h1 style='margin:0 0 4px'>Daily summary — {escape(day)}</h1>"
        f"<p style='color:#666;margin:0 0 16px'>"
        f"What happened while you were away, triaged for your attention."
        f"</p>"
        f"{needs_you}{handled}{heads_up}"
        f"{_CALIBRATION_FOOTER}"
        f"</div>"
    )


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------
async def send_summary_email(
    *,
    token: str,
    html: str,
    subject: str,
    to: list[str],
) -> None:
    """Send the rendered summary to *to* via Graph ``/me/sendMail``.

    Delegates to :func:`entrabot.tools.email.send_email` so the codebase
    has exactly one Graph mail-send path. Kept as a thin wrapper because
    this module's call-sites (scheduler, mcp_server) pin the kwargs
    ``html``/``subject``/``to`` and the scheduler-specific semantics
    (always HTML, always new thread) live here.
    """
    from entrabot.tools.audit import log_event
    from entrabot.tools.email import send_email

    recipients = ",".join(to)
    log_event(
        action="send_daily_summary",
        resource=recipients,
        outcome="pending",
        metadata={"recipient_count": len(to)},
        attribution_type="agent",
    )
    try:
        await send_email(
            to=to,
            subject=subject,
            body=html,
            content_type="HTML",
            token=token,
        )
    except Exception as exc:
        log_event(
            action="send_daily_summary",
            resource=recipients,
            outcome="failure",
            metadata={
                "recipient_count": len(to),
                "error_type": type(exc).__name__,
            },
            attribution_type="agent",
        )
        raise

    try:
        log_event(
            action="send_daily_summary",
            resource=recipients,
            outcome="success",
            metadata={"recipient_count": len(to)},
            attribution_type="agent",
        )
    except Exception as exc:
        raise PostSendAuditError(exc) from exc


# ---------------------------------------------------------------------------
# Archive
# ---------------------------------------------------------------------------
def archive_summary(*, day: str, html: str, buckets: SummaryBuckets) -> str:
    """Persist the rendered summary + sidecar counts via the memory backend.

    Returns the backend key for the HTML body (e.g. ``"summaries/2026-04-17.html"``).
    """
    backend = get_backend()
    html_key = f"summaries/{day}.html"
    backend.write_text(html_key, html)

    sidecar = {
        "day": day,
        "counts": {k: len(v) for k, v in buckets.items()},
    }
    backend.write_text(f"summaries/{day}.json", json.dumps(sidecar, indent=2))
    return html_key


# ---------------------------------------------------------------------------
# Scheduling and send claims
# ---------------------------------------------------------------------------
def scheduled_summary_day(trigger: datetime) -> str:
    """Return the UTC day completed by a scheduled 5pm-Pacific trigger."""
    trigger_utc = trigger if trigger.tzinfo is not None else trigger.replace(tzinfo=UTC)
    trigger_utc = trigger_utc.astimezone(UTC)
    return (trigger_utc - timedelta(days=1)).strftime("%Y-%m-%d")


def _send_claim_key(day: str) -> str:
    return f"summaries/{day}.send.json"


def _claim_payload(
    status: str,
    now: datetime,
    *,
    claim_id: str,
    error: str | None = None,
) -> str:
    payload: dict[str, object] = {
        "status": status,
        "updated_at": now.isoformat(),
        "claim_id": claim_id,
    }
    if error:
        payload["error"] = error[:200]
    return json.dumps(payload, sort_keys=True)


def claim_summary_send(day: str, *, now: datetime | None = None) -> str | None:
    """Atomically claim a scheduled summary send and return its ownership token."""
    now = now or datetime.now(UTC)
    backend = get_backend()
    key = _send_claim_key(day)
    with backend.exclusive_key_lock(key):
        existing, etag = backend.read_text_with_etag(key)
        if existing:
            try:
                state = json.loads(existing)
            except json.JSONDecodeError:
                state = {}
            if state.get("status") == "sent":
                return None
            if state.get("status") == "claimed":
                try:
                    claimed_at = datetime.fromisoformat(str(state["updated_at"]))
                    if claimed_at.tzinfo is None:
                        claimed_at = claimed_at.replace(tzinfo=UTC)
                    age = (now.astimezone(UTC) - claimed_at.astimezone(UTC)).total_seconds()
                    if age < CLAIM_LEASE_SECONDS:
                        return None
                except (KeyError, TypeError, ValueError):
                    return None
        claim_id = secrets.token_hex(16)
        payload = _claim_payload("claimed", now, claim_id=claim_id)
        try:
            if existing is None:
                backend.write_text(key, payload, if_absent=True)
            else:
                backend.write_text(key, payload, if_match=etag)
            return claim_id
        except Exception as exc:
            from entrabot.storage.blob import ConcurrencyError

            if isinstance(exc, ConcurrencyError):
                return None
            raise


def mark_summary_sent(
    day: str,
    *,
    claim_id: str,
    sent_at: datetime | None = None,
) -> bool:
    """Transition a matching claim to sent; stale owners return False."""
    backend = get_backend()
    key = _send_claim_key(day)
    with backend.exclusive_key_lock(key):
        existing, etag = backend.read_text_with_etag(key)
        if not existing:
            return False
        try:
            state = json.loads(existing)
        except json.JSONDecodeError:
            return False
        if state.get("status") == "sent" and state.get("claim_id") == claim_id:
            return True
        if state.get("status") != "claimed" or state.get("claim_id") != claim_id:
            return False
        payload = _claim_payload(
            "sent",
            sent_at or datetime.now(UTC),
            claim_id=claim_id,
        )
        try:
            backend.write_text(key, payload, if_match=etag)
            return True
        except Exception as exc:
            from entrabot.storage.blob import ConcurrencyError

            if isinstance(exc, ConcurrencyError):
                return False
            raise


def mark_summary_send_failed(
    day: str,
    *,
    claim_id: str,
    failed_at: datetime | None = None,
    error: str = "send failed",
) -> bool:
    """Transition only a matching claim to failed; stale owners return False."""
    backend = get_backend()
    key = _send_claim_key(day)
    with backend.exclusive_key_lock(key):
        existing, etag = backend.read_text_with_etag(key)
        if not existing:
            return False
        try:
            state = json.loads(existing)
        except json.JSONDecodeError:
            return False
        if state.get("status") != "claimed" or state.get("claim_id") != claim_id:
            return False
        payload = _claim_payload(
            "failed",
            failed_at or datetime.now(UTC),
            claim_id=claim_id,
            error=error,
        )
        try:
            backend.write_text(key, payload, if_match=etag)
            return True
        except Exception as exc:
            from entrabot.storage.blob import ConcurrencyError

            if isinstance(exc, ConcurrencyError):
                return False
            raise


def next_run_at(*, now: datetime, hour_pdt: int = 17) -> datetime:
    """Return the next 5pm-PDT trigger strictly in the future (UTC-aware)."""
    pdt_now = (now - PDT_OFFSET).replace(tzinfo=None)
    trigger = pdt_now.replace(hour=hour_pdt, minute=0, second=0, microsecond=0)
    if pdt_now >= trigger:
        trigger = trigger + timedelta(days=1)
    return (trigger + PDT_OFFSET).replace(tzinfo=UTC)
