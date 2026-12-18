"""Tests for daily_summary — 5pm PDT triage of the interaction log.

Reads one UTC day of interactions, triages them into three buckets
(needs_you, handled, heads_up), renders an HTML email, sends via
Graph Mail.Send, and archives the rendered summary at
``<data_dir>/summaries/YYYY-MM-DD.html``.

The triage heuristic is deterministic and rule-based (no LLM):

- **needs_you**: inbound entries without a subsequent outbound from
  the agent to the same counterparty on the same day (pending).
- **handled**: outbound entries that came after an inbound from the
  same counterparty (a reply).
- **heads_up**: outbound entries with no prior inbound from the same
  counterparty (agent-initiated).
"""

from __future__ import annotations

import multiprocessing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from entrabot.tools.daily_summary import (
    GRAPH_SENDMAIL_URL,
    archive_summary,
    claim_summary_send,
    mark_summary_send_failed,
    mark_summary_sent,
    next_run_at,
    render_summary_html,
    scheduled_summary_day,
    send_summary_email,
    triage_interactions,
)


@pytest.fixture
def tmp_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ENTRABOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ENTRABOT_BLOB_ENDPOINT", raising=False)
    monkeypatch.delenv("ENTRABOT_BLOB_CONTAINER", raising=False)
    return tmp_path


def _claim_from_process(data_dir: str, barrier, queue) -> None:
    import os

    os.environ["ENTRABOT_DATA_DIR"] = data_dir
    os.environ["ENTRABOT_KEEP_MEMORY_LOCAL"] = "true"
    os.environ.pop("ENTRABOT_BLOB_ENDPOINT", None)
    os.environ.pop("ENTRABOT_BLOB_CONTAINER", None)
    barrier.wait()
    now = datetime(2026, 4, 17, 0, 1, tzinfo=UTC)
    queue.put(claim_summary_send("2026-04-16", now=now))


def _entry(
    *,
    ts: str,
    channel: str,
    direction: str,
    sender: str,
    recipient: str | None = None,
    summary: str = "msg",
    metadata: dict | None = None,
) -> dict:
    e: dict = {
        "id": f"id-{ts}",
        "ts": ts,
        "channel": channel,
        "direction": direction,
        "sender": sender,
        "summary": summary,
    }
    if recipient is not None:
        e["recipient"] = recipient
    if metadata is not None:
        e["metadata"] = metadata
    return e


# ---------------------------------------------------------------------------
# triage_interactions
# ---------------------------------------------------------------------------
class TestTriage:
    def test_empty_returns_empty_buckets(self) -> None:
        buckets = triage_interactions([])
        assert buckets == {"needs_you": [], "handled": [], "heads_up": []}

    def test_unanswered_inbound_goes_to_needs_you(self) -> None:
        entries = [
            _entry(
                ts="2026-04-16T10:00:00+00:00",
                channel="email",
                direction="inbound",
                sender="alice.example@example.com",
                summary="Re: Project Apollo",
            ),
        ]
        buckets = triage_interactions(entries)
        assert len(buckets["needs_you"]) == 1
        assert buckets["needs_you"][0]["summary"] == "Re: Project Apollo"
        assert buckets["handled"] == []
        assert buckets["heads_up"] == []

    def test_answered_inbound_is_handled(self) -> None:
        entries = [
            _entry(
                ts="2026-04-16T10:00:00+00:00",
                channel="email",
                direction="inbound",
                sender="alice.example@example.com",
                summary="Re: Project Apollo",
            ),
            _entry(
                ts="2026-04-16T10:30:00+00:00",
                channel="email",
                direction="outbound",
                sender="entrabot-agent",
                recipient="alice.example@example.com",
                summary="Thanks for sharing — three quick thoughts",
            ),
        ]
        buckets = triage_interactions(entries)
        assert buckets["needs_you"] == []
        assert len(buckets["handled"]) == 1
        assert buckets["handled"][0]["summary"].startswith("Thanks for sharing")
        assert buckets["heads_up"] == []

    @pytest.mark.parametrize("action", ["add_teams_reaction", "remove_teams_reaction"])
    def test_a_reaction_does_not_count_as_a_reply(self, action: str) -> None:
        """Reacting to a message is not answering it, so it stays under needs-you."""
        chat = "19:xyz@unq.gbl.spaces"
        entries = [
            _entry(
                ts="2026-04-16T10:00:00+00:00",
                channel="teams_dm",
                direction="inbound",
                sender="Alice",
                summary="Can you check the build?",
                metadata={"chat_id": chat},
            ),
            {
                **_entry(
                    ts="2026-04-16T10:01:00+00:00",
                    channel="teams_dm",
                    direction="outbound",
                    sender="entrabot-agent",
                    recipient=chat,
                    summary="reacted to message 1",
                ),
                "action": action,
            },
        ]

        buckets = triage_interactions(entries)

        assert [e["summary"] for e in buckets["needs_you"]] == ["Can you check the build?"]
        assert buckets["handled"] == []
        assert buckets["heads_up"] == []

    def test_a_reaction_alone_is_not_a_heads_up(self) -> None:
        entries = [
            {
                **_entry(
                    ts="2026-04-16T10:01:00+00:00",
                    channel="teams_group",
                    direction="outbound",
                    sender="entrabot-agent",
                    recipient="19:group@thread.v2",
                    summary="reacted to message 1",
                ),
                "action": "add_teams_reaction",
            },
        ]
        assert triage_interactions(entries) == {"needs_you": [], "handled": [], "heads_up": []}

    def test_agent_initiated_outbound_is_heads_up(self) -> None:
        entries = [
            _entry(
                ts="2026-04-16T09:00:00+00:00",
                channel="teams_dm",
                direction="outbound",
                sender="entrabot-agent",
                recipient="19:xyz@unq.gbl.spaces",
                summary="Heads up — I updated the phase plan",
            ),
        ]
        buckets = triage_interactions(entries)
        assert buckets["needs_you"] == []
        assert buckets["handled"] == []
        assert len(buckets["heads_up"]) == 1

    def test_multiple_threads_independent(self) -> None:
        entries = [
            # Thread A: inbound from Alice, no reply → needs_you
            _entry(
                ts="2026-04-16T10:00:00+00:00",
                channel="email",
                direction="inbound",
                sender="alice@example.com",
                summary="Question about Apollo",
            ),
            # Thread B: inbound from Dave, agent replied → handled
            _entry(
                ts="2026-04-16T11:00:00+00:00",
                channel="teams_group",
                direction="inbound",
                sender="Dave Fixture",
                summary="What's your take?",
                metadata={"chat_id": "19:group@thread.v2"},
            ),
            _entry(
                ts="2026-04-16T11:05:00+00:00",
                channel="teams_group",
                direction="outbound",
                sender="entrabot-agent",
                recipient="19:group@thread.v2",
                summary="My take is ...",
            ),
            # Thread C: agent DM'd the user unprompted → heads_up
            _entry(
                ts="2026-04-16T12:00:00+00:00",
                channel="teams_dm",
                direction="outbound",
                sender="entrabot-agent",
                recipient="19:alex@unq.gbl.spaces",
                summary="Phase 2 shipped",
            ),
        ]
        buckets = triage_interactions(entries)
        assert len(buckets["needs_you"]) == 1
        assert buckets["needs_you"][0]["sender"] == "alice@example.com"
        assert len(buckets["handled"]) == 1
        assert buckets["handled"][0]["recipient"] == "19:group@thread.v2"
        assert len(buckets["heads_up"]) == 1
        assert buckets["heads_up"][0]["summary"] == "Phase 2 shipped"

    def test_inbound_from_agent_upn_is_filtered(self) -> None:
        """Agent's own emails echoed back (Sent-Items leak) must not surface.

        /me/messages returns the whole mailbox including Sent Items. Before
        the mcp_server self-echo filter shipped (commit 85c8d78), outbound
        agent emails were being logged as ``direction=inbound`` with
        ``sender=<agent_upn>`` and then showing up in Needs-you. Belt-and-
        suspenders: the summary must also drop those entries so stale log
        lines don't haunt the sponsor.
        """
        entries = [
            _entry(
                ts="2026-04-17T23:11:00+00:00",
                channel="email",
                direction="inbound",
                sender="entrabot-agent@fabrikam.onmicrosoft.com",
                summary="EntraBot email pipeline test",
            ),
            _entry(
                ts="2026-04-17T23:12:00+00:00",
                channel="email",
                direction="inbound",
                sender="alice@example.com",
                summary="Actually needs attention",
            ),
        ]
        buckets = triage_interactions(entries, agent_upn="entrabot-agent@fabrikam.onmicrosoft.com")
        assert len(buckets["needs_you"]) == 1
        assert buckets["needs_you"][0]["sender"] == "alice@example.com"

    def test_inbound_from_agent_upn_filter_is_case_insensitive(self) -> None:
        entries = [
            _entry(
                ts="2026-04-17T23:11:00+00:00",
                channel="email",
                direction="inbound",
                sender="EntraBot-Agent@Fabrikam.Onmicrosoft.com",
                summary="self-echo with mixed case",
            ),
        ]
        buckets = triage_interactions(entries, agent_upn="entrabot-agent@fabrikam.onmicrosoft.com")
        assert buckets == {"needs_you": [], "handled": [], "heads_up": []}

    def test_no_agent_upn_means_no_filtering(self) -> None:
        """Backwards compat: callers that don't pass agent_upn get old behavior."""
        entries = [
            _entry(
                ts="2026-04-17T23:11:00+00:00",
                channel="email",
                direction="inbound",
                sender="entrabot-agent@fabrikam.onmicrosoft.com",
                summary="Would be filtered if upn were passed",
            ),
        ]
        buckets = triage_interactions(entries)
        assert len(buckets["needs_you"]) == 1


# ---------------------------------------------------------------------------
# render_summary_html
# ---------------------------------------------------------------------------
class TestRender:
    def test_html_includes_all_bucket_headers(self) -> None:
        buckets = {"needs_you": [], "handled": [], "heads_up": []}
        html = render_summary_html(buckets, day="2026-04-16")
        # Headers are present regardless of whether the bucket has entries
        assert "Needs you" in html
        assert "Handled" in html
        assert "Heads-up" in html
        assert "2026-04-16" in html

    def test_html_renders_entries(self) -> None:
        buckets = {
            "needs_you": [
                {
                    "sender": "alice@example.com",
                    "summary": "Question about Apollo",
                    "channel": "email",
                    "ts": "2026-04-16T10:00:00+00:00",
                }
            ],
            "handled": [],
            "heads_up": [],
        }
        html = render_summary_html(buckets, day="2026-04-16")
        assert "alice@example.com" in html
        assert "Question about Apollo" in html

    def test_html_empty_bucket_shows_placeholder(self) -> None:
        buckets = {"needs_you": [], "handled": [], "heads_up": []}
        html = render_summary_html(buckets, day="2026-04-16")
        # Empty buckets show a "nothing here" placeholder, not a bare header.
        assert "—" in html or "Nothing" in html or "nothing" in html

    def test_html_has_calibration_footer(self) -> None:
        """The summary invites the sponsor to recalibrate what lands where."""
        buckets = {"needs_you": [], "handled": [], "heads_up": []}
        html = render_summary_html(buckets, day="2026-04-16")
        # Footer should mention how to calibrate (feedback loop)
        lower = html.lower()
        assert "calibrat" in lower or "feedback" in lower or "reply" in lower


# ---------------------------------------------------------------------------
# send_summary_email
# ---------------------------------------------------------------------------
class TestSendSummary:
    @pytest.mark.asyncio
    async def test_sends_to_graph_sendmail(self, monkeypatch) -> None:
        captured: dict = {}

        def handler(request):
            captured["url"] = str(request.url)
            captured["json"] = request.read()
            captured["headers"] = dict(request.headers)
            return httpx.Response(202)

        monkeypatch.setattr("entrabot.tools.audit.log_event", lambda **_kwargs: {})

        with respx.mock:
            respx.post(GRAPH_SENDMAIL_URL).mock(side_effect=handler)
            await send_summary_email(
                token="tok",
                html="<p>hi</p>",
                subject="Daily summary — 2026-04-16",
                to=["alice@example.com"],
            )

        assert "sendMail" in captured["url"]
        assert captured["headers"]["authorization"] == "Bearer tok"
        body = captured["json"].decode()
        assert "alice@example.com" in body
        assert "Daily summary" in body
        assert "&lt;p&gt;hi&lt;/p&gt;" in body or "<p>hi</p>" in body

    @pytest.mark.asyncio
    async def test_401_raises_token_expired(self, monkeypatch) -> None:
        from entrabot.errors import TokenExpiredError

        monkeypatch.setattr("entrabot.tools.audit.log_event", lambda **_kwargs: {})

        with respx.mock:
            respx.post(GRAPH_SENDMAIL_URL).mock(return_value=httpx.Response(401))
            with pytest.raises(TokenExpiredError):
                await send_summary_email(
                    token="tok",
                    html="<p>hi</p>",
                    subject="s",
                    to=["alice@example.com"],
                )

    @pytest.mark.asyncio
    async def test_audits_pending_before_send(self, monkeypatch) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_log_event(**kwargs):
            calls.append(("audit", kwargs))
            return {"event_id": "evt-1", **kwargs}

        async def fake_send_email(**kwargs):
            assert calls, "audit must happen before email dispatch"
            calls.append(("send", kwargs))

        monkeypatch.setattr("entrabot.tools.audit.log_event", fake_log_event)
        monkeypatch.setattr("entrabot.tools.email.send_email", fake_send_email)

        await send_summary_email(
            token="tok",
            html="<p>secret body content</p>",
            subject="Daily summary",
            to=["alice@example.com", "bob@example.com"],
        )

        assert calls[0][0] == "audit"
        assert calls[0][1]["action"] == "send_daily_summary"
        assert calls[0][1]["outcome"] == "pending"
        assert calls[0][1]["resource"] == "alice@example.com,bob@example.com"
        assert "secret body content" not in repr(calls[0][1])
        assert calls[1][0] == "send"

    @pytest.mark.asyncio
    async def test_audits_success_after_send(self, monkeypatch) -> None:
        audit_events: list[dict] = []

        def fake_log_event(**kwargs):
            audit_events.append(kwargs)
            return {"event_id": f"evt-{len(audit_events)}", **kwargs}

        async def fake_send_email(**_kwargs):
            return None

        monkeypatch.setattr("entrabot.tools.audit.log_event", fake_log_event)
        monkeypatch.setattr("entrabot.tools.email.send_email", fake_send_email)

        await send_summary_email(
            token="tok",
            html="<p>summary body</p>",
            subject="Daily summary",
            to=["alice@example.com"],
        )

        assert [event["outcome"] for event in audit_events] == ["pending", "success"]
        assert all(event["resource"] == "alice@example.com" for event in audit_events)
        assert all("summary body" not in repr(event) for event in audit_events)

    @pytest.mark.asyncio
    async def test_audits_failure_and_reraises_send_error(self, monkeypatch) -> None:
        audit_events: list[dict] = []

        def fake_log_event(**kwargs):
            audit_events.append(kwargs)
            return {"event_id": f"evt-{len(audit_events)}", **kwargs}

        async def fake_send_email(**_kwargs):
            raise RuntimeError("graph send failed")

        monkeypatch.setattr("entrabot.tools.audit.log_event", fake_log_event)
        monkeypatch.setattr("entrabot.tools.email.send_email", fake_send_email)

        with pytest.raises(RuntimeError, match="graph send failed"):
            await send_summary_email(
                token="tok",
                html="<p>private summary body</p>",
                subject="Daily summary",
                to=["alice@example.com"],
            )

        assert [event["outcome"] for event in audit_events] == ["pending", "failure"]
        assert audit_events[-1]["action"] == "send_daily_summary"
        assert audit_events[-1]["resource"] == "alice@example.com"
        assert "private summary body" not in repr(audit_events)

    @pytest.mark.asyncio
    async def test_audit_failure_prevents_email_dispatch(self, monkeypatch) -> None:
        from entrabot.errors import AuditAttributionError

        send_called = False

        def fake_log_event(**kwargs):
            assert kwargs["outcome"] == "pending"
            raise AuditAttributionError(
                action=kwargs["action"],
                resource=kwargs["resource"],
            )

        async def fake_send_email(**_kwargs):
            nonlocal send_called
            send_called = True

        monkeypatch.setattr("entrabot.tools.audit.log_event", fake_log_event)
        monkeypatch.setattr("entrabot.tools.email.send_email", fake_send_email)

        with pytest.raises(AuditAttributionError):
            await send_summary_email(
                token="tok",
                html="<p>private summary body</p>",
                subject="Daily summary",
                to=["alice@example.com"],
            )

        assert not send_called

    @pytest.mark.asyncio
    async def test_success_audit_failure_surfaces_after_graph_acceptance(self, monkeypatch) -> None:
        from entrabot.tools.daily_summary import PostSendAuditError

        async def fake_send_email(**_kwargs):
            return None

        def fake_log_event(**kwargs):
            if kwargs["outcome"] == "success":
                raise RuntimeError("audit disk full")
            return {"event_id": "evt-pending", **kwargs}

        monkeypatch.setattr("entrabot.tools.email.send_email", fake_send_email)
        monkeypatch.setattr("entrabot.tools.audit.log_event", fake_log_event)

        with pytest.raises(PostSendAuditError, match="audit disk full"):
            await send_summary_email(
                token="tok",
                html="<p>summary</p>",
                subject="Daily summary",
                to=["alice@example.com"],
            )


# ---------------------------------------------------------------------------
# archive_summary
# ---------------------------------------------------------------------------
class TestArchive:
    def test_writes_html_to_summaries_dir(self, tmp_data_dir: Path) -> None:
        buckets = {"needs_you": [], "handled": [], "heads_up": []}
        key = archive_summary(day="2026-04-16", html="<p>hi</p>", buckets=buckets)
        assert key == "summaries/2026-04-16.html"
        # LocalBackend (the default) writes into <data_dir>/<key>
        assert (tmp_data_dir / key).read_text() == "<p>hi</p>"

    def test_writes_sidecar_json_with_bucket_counts(self, tmp_data_dir: Path) -> None:
        """A sidecar .json captures counts for quick programmatic access."""
        import json

        buckets = {
            "needs_you": [{"summary": "a"}, {"summary": "b"}],
            "handled": [{"summary": "c"}],
            "heads_up": [],
        }
        archive_summary(day="2026-04-16", html="<p>x</p>", buckets=buckets)

        sidecar = tmp_data_dir / "summaries" / "2026-04-16.json"
        assert sidecar.exists()
        data = json.loads(sidecar.read_text())
        assert data["counts"] == {"needs_you": 2, "handled": 1, "heads_up": 0}
        assert data["day"] == "2026-04-16"


# ---------------------------------------------------------------------------
# next_run_at — 5pm PDT cron
# ---------------------------------------------------------------------------
class TestNextRunAt:
    def test_before_5pm_pdt_returns_today_5pm(self) -> None:
        # 10:00 PDT = 17:00 UTC
        now = datetime(2026, 4, 16, 17, 0, tzinfo=UTC)
        nxt = next_run_at(now=now)
        # 5pm PDT on 2026-04-16 is 00:00 UTC 2026-04-17 (PDT = UTC-7)
        assert nxt == datetime(2026, 4, 17, 0, 0, tzinfo=UTC)

    def test_after_5pm_pdt_returns_tomorrow_5pm(self) -> None:
        # 01:00 UTC on Apr 17 = 18:00 PDT on Apr 16 (past the 5pm PDT trigger)
        now = datetime(2026, 4, 17, 1, 0, tzinfo=UTC)
        nxt = next_run_at(now=now)
        assert nxt == datetime(2026, 4, 18, 0, 0, tzinfo=UTC)

    def test_exactly_5pm_pdt_returns_tomorrow(self) -> None:
        # Exactly at the trigger — don't run it twice, bump to next day.
        now = datetime(2026, 4, 17, 0, 0, tzinfo=UTC)
        nxt = next_run_at(now=now)
        assert nxt == datetime(2026, 4, 18, 0, 0, tzinfo=UTC)


class TestScheduledSummaryClaims:
    def test_scheduled_day_is_previous_utc_day(self) -> None:
        trigger = datetime(2026, 4, 17, 0, 0, tzinfo=UTC)
        assert scheduled_summary_day(trigger) == "2026-04-16"

    def test_claim_and_sent_marker_are_durable(self, tmp_data_dir: Path) -> None:
        now = datetime(2026, 4, 17, 0, 1, tzinfo=UTC)
        claim_id = claim_summary_send("2026-04-16", now=now)
        assert claim_id is not None
        assert claim_summary_send("2026-04-16", now=now) is None
        assert mark_summary_sent("2026-04-16", claim_id=claim_id, sent_at=now)
        assert claim_summary_send("2026-04-16", now=now) is None

    def test_failed_claim_can_retry_and_is_not_a_sent_marker(self, tmp_data_dir: Path) -> None:
        now = datetime(2026, 4, 17, 0, 1, tzinfo=UTC)
        claim_id = claim_summary_send("2026-04-16", now=now)
        assert claim_id is not None
        assert mark_summary_send_failed(
            "2026-04-16",
            claim_id=claim_id,
            failed_at=now,
            error="timeout",
        )
        assert claim_summary_send("2026-04-16", now=now) is not None

    def test_stale_claim_cannot_overwrite_newer_sent_marker(self, tmp_data_dir: Path) -> None:
        now = datetime(2026, 4, 17, 0, 1, tzinfo=UTC)
        stale_claim = claim_summary_send("2026-04-16", now=now)
        assert stale_claim is not None

        reclaimed_claim = claim_summary_send(
            "2026-04-16",
            now=now + timedelta(hours=2),
        )
        assert reclaimed_claim is not None
        assert mark_summary_sent(
            "2026-04-16",
            claim_id=reclaimed_claim,
            sent_at=now,
        )

        assert not mark_summary_send_failed(
            "2026-04-16",
            claim_id=stale_claim,
            failed_at=now,
            error="late stale worker",
        )
        assert claim_summary_send("2026-04-16", now=now) is None

    def test_concurrent_process_claims_have_one_winner(self, tmp_data_dir: Path) -> None:
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(6)
        queue = ctx.Queue()
        processes = [
            ctx.Process(
                target=_claim_from_process,
                args=(str(tmp_data_dir), barrier, queue),
            )
            for _ in range(6)
        ]
        for process in processes:
            process.start()
        try:
            for process in processes:
                # The wait only bounds a hang. Six interpreters starting at once need
                # more than a few seconds on a busy Windows machine.
                process.join(timeout=120)
                assert process.exitcode == 0
            winners = [queue.get(timeout=2) for _ in processes]
        finally:
            for process in processes:
                if process.is_alive():
                    process.kill()
                    process.join()

        assert sum(claim_id is not None for claim_id in winners) == 1


class TestArchiveOnWindowsLocale:
    """The summary is full of emoji and people's names, and Windows defaults to cp1252.

    Archiving happens before sending, so an archive that can't encode the HTML meant the
    daily summary email never went out on a Windows machine using local memory.
    """

    def test_archives_the_real_rendered_summary(
        self, tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from entrabot.storage.backend import get_backend
        from tests.locale_codec import force_locale_codec, force_windows_newlines

        force_locale_codec(monkeypatch)
        force_windows_newlines(monkeypatch)
        buckets = {
            "needs_you": [
                _entry(
                    ts="2026-04-16T10:00:00+00:00",
                    channel="teams",
                    direction="inbound",
                    sender="José",
                    summary="José asked about the Zürich offsite — “urgent”",
                )
            ],
            "handled": [],
            "heads_up": [],
        }
        html = render_summary_html(buckets, day="2026-04-16")
        assert not html.isascii(), "the rendered summary is expected to carry emoji headings"

        key = archive_summary(day="2026-04-16", html=html, buckets=buckets)

        assert "\n" in html, "the rendered summary is expected to span lines"
        assert get_backend().read_text(key) == html
        # Byte for byte what a blob store would hold: UTF-8, and no "\r" added on Windows.
        assert (tmp_data_dir / key).read_bytes() == html.encode("utf-8")
