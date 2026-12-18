# GitHub Copilot CLI

## Connect Entrabot

Setup writes the same `entrabot` stdio server entry into `$COPILOT_HOME/mcp-config.json`, which defaults to `~/.copilot/mcp-config.json` when `COPILOT_HOME` is unset. Copilot CLI runs the identical `entrabot-mcp` binary used by every other host — there is no Copilot-specific build or code path. See [Quickstart](../getting-started/quickstart.md) for setup and [Configuration Reference](../guides/configuration.md) for the full list of environment variables setup writes.

## Incoming messages and sponsor replies

Copilot CLI does not receive Entrabot's `notifications/claude/channel` push as a new model turn — it has no equivalent mechanism for a server to inject content into the conversation out of band. Background polling still runs; it just doesn't reach the model directly.

For `send_teams_message`, server-side host detection (the connected client's `clientInfo.name`) auto-blocks the call after sending until a verified sponsor reply arrives in any watched chat, then returns it inline as `sponsor_reply`, including the originating `chat_id`. Use that returned `chat_id` for any follow-up `send_teams_message` call — it may differ from the chat you just messaged — no separate wait call is needed, and the loop continues automatically each time you send and the sponsor replies.

To **start listening without sending a message first** (e.g., "turn on Entrabot and wait for my Teams DM"), call `wait_for_sponsor_dm(timeout_seconds=0)` directly. It sleeps inside the MCP server with **zero idle token burn**, polls Teams every 5 seconds, displays the listener dog progress banner, and exits cleanly on Ctrl+C.

**Never use Copilot CLI's `/every` or `manage_schedule` to poll Entrabot.** Scheduling a recurring prompt that calls `read_interactions`, `read_teams_messages`, or `watch_teams_replies` triggers a full LLM turn on every tick and burns tokens continuously while idle. The MCP server mechanically detects and refuses repeated unchanged read/watch polls (`PollingLoopDetectedError`) while never blocking `wait_for_sponsor_dm` or `send_teams_message`'s built-in auto-wait.

Lack of channel push changes only how a message reaches the model turn; the underlying Teams poll (5s) and, in Agent User mode, the email poll (60s) keep running exactly as they do on any other host. See [Clients Overview](overview.md) for how host detection decides between channel-push and auto-wait behavior.

## Optional persona-sati

If a persona-sati MCP server is configured, call `bootstrap_session()` before answering the user's first substantive question or making external tool calls — Copilot CLI does not inject FastMCP's `instructions` field into the model's system prompt by default (though recent builds offer `--allow-all-mcp-server-instructions` for MCP server instructions), so the same bootstrap requirement applies here. See [Persona-Sati Host Bootstrap](persona-sati-host-bootstrap.md) for the full protocol.
