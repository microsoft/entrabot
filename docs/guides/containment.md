# Process Containment

On macOS and Linux, Entrabot's MCP server runs inside an operating-system sandbox by default.
The sandbox limits what the server process can read, write and connect to, so a server that
is tricked by a message, a document or a tool argument still can't read your other files or
send data to a host that isn't Microsoft's.

This guide covers what the sandbox allows, how to check it, where refusals are logged, and how
to turn it off. For the design, see [Security Boundaries](../architecture/security-boundaries.md#process-containment).

## Status by platform

| Platform | Sandbox | Status |
|---|---|---|
| macOS | Seatbelt (`sandbox-exec`) with a profile generated at each start | On by default. An earlier profile was run for real with an agent: sign-in, Graph reads, the background polls and the refusals below. That profile was then attacked and broken (a keychain item of another program and the clipboard were read from inside), and changed: no system service is reachable, it cannot listen, and for an agent the launcher keeps the certificate key outside the sandbox. The changed sandbox was attacked in three more rounds (each found something, and each finding but one is closed) and then run for real with a licensed agent in a throwaway macOS 27.2 virtual machine: sign-in through the launcher, Teams, mail, files and the polls. Not run since the changes: inbound pushes. See the [Verification Record](../project/verification.md). |
| Linux | bubblewrap (`bwrap`) with `xdg-dbus-proxy` and a system-call filter | On by default when both programs are installed, the system lets `bwrap` create a sandbox, and the machine is x86-64 or arm64. Run for real on Ubuntu 24.04 (x86-64) with a throwaway agent: the agent signed in inside the sandbox, the server answered over MCP as the agent, and attacks from inside the sandbox failed. A licensed agent then sent and read a Teams message, sent mail and listed files from inside it. Inbound Teams messages and mail from the sponsor were pushed to the host. On arm64 (Ubuntu 24.04 in a virtual machine) the sandbox was attacked without an agent and held. Not run: an agent on arm64, other distributions. Otherwise (for example stock Ubuntu 24.04; see [troubleshooting](../troubleshooting/containment.md#linux-bwrap-is-installed-but-the-server-is-not-contained)) the server runs uncontained and says so. |
| Windows | none | Not contained. The server runs with all of its user's rights. |
| Any | Microsoft eXecution Container (MXC) | Used first when its executor is installed and trusted. Implemented and unit-tested, not yet run. |

## What the contained server can do

**Read:** the repository and its virtual environment, Entrabot's state (`~/.entrabot`), the
sign-in cache. Nothing else under your home directory. On macOS an agent's certificate key
stays outside: the launcher reads it and gives the contained server the signed sign-in
assertions it asks for, so the sandbox has no way to the keychain. (A delegated-only setup,
with no agent, keeps its sign-in cache in the keychain, and only then is
`~/Library/Keychains` and the key service allowed.) On macOS also
nothing else under `/Users` or `/Volumes`, so other users' folders, `/Users/Shared` and other
disks are out of reach. The system's programs and libraries (`/System`, `/usr`, `/Library`,
`/opt`, `/private/etc`, `/Applications`) stay readable, because Python and its libraries load
from there. Its folders of variable data do not: `/private/var` (which holds your account's
app caches and temporary files, under `/private/var/folders`), the real `/tmp`, and `Logs`,
`Preferences`, `Application Support` and `Caches` under `/Library`. On Linux
only `/usr`, `/etc` and the `/bin`, `/sbin` and `/lib*` folders are there besides the allowed
ones: other users' folders, other disks, `/run` and `/var` do not exist inside the sandbox.

**Reach other programs:** no. The server can't ask something outside the sandbox to act for
it. On Linux it has none of the computer's Unix sockets (the session bus, systemd, the SSH
and GPG agents, Docker), can't create namespaces or mounts of its own, and reaches the
keyring through a filtering proxy that passes calls to the key store and nothing else. On
macOS it can't open files or apps through Launch Services (`open`) or send Apple Events.

**Other processes (macOS):** the server cannot list them, signal them or read their details,
with one exception that could not be closed: by guessing a process number it can read the
command line and start-up environment of any program of yours that is not one of Apple's
own, which includes the shell or MCP host that started Entrabot. (The launcher itself restarts with a cleaned environment, so it holds nothing the server does not get.) Do not keep a secret in the
environment of a program running under the same account, or run the agent under an account
of its own. On Linux the server sees no process but its own.

**Environment:** its own settings (`ENTRABOT_*`, `PERSONA_SATI_*`), `PATH`, the language
settings and a few more. Other variables in the shell or MCP host that started it, such as a
token for another service, are not passed on.

**Write:** only the folders the server writes: its logs, audit records, data and temporary
files (`~/.entrabot/logs`, `audit`, `data` and `tmp`, or wherever you moved them) and the
sign-in cache. Not `~/.entrabot` itself: the launcher reads its settings there
(`global.env`, `.env`) and keeps its own records in `~/.entrabot/runtime`, and a server that
could write those could turn containment off for the next start. Not the repository, not the
rest of your home directory, not `/tmp` (the server's `TMPDIR` points inside its state). If
one of the writable folders turns out to be a link, the server does not start.

**Connect:** only through a proxy that the launcher runs outside the sandbox. The proxy opens
TLS tunnels on port 443 to these hosts and refuses everything else:

- `login.microsoftonline.com`
- `graph.microsoft.com`
- `agent365.svc.cloud.microsoft` (Work IQ, Agent 365 telemetry)
- `*.sharepoint.com` (Graph file downloads redirect there). Anyone can register a SharePoint
  tenant, so this lets the server reach one that is not yours. Set
  `ENTRABOT_SANDBOX_SHAREPOINT_HOSTS` to your tenant's own hosts, for example
  `contoso.sharepoint.com,contoso-my.sharepoint.com`, to replace the wildcard.
- the Azure Blob endpoint, when cloud memory is on
- persona-sati's host, when `PERSONA_SATI_MCP_URL` is set
- anything in `ENTRABOT_SANDBOX_EXTRA_HOSTS`

The proxy sees host names only; TLS stays end to end. DNS isn't reachable from inside the
sandbox. Anything the server starts, such as a persona-sati token command, inherits the same
limits.

On Linux the key store is not narrowed to Entrabot's own key: the server can read and change
every secret your keyring holds. On macOS an agent's server cannot reach the keychain at all.
It can still ask the launcher for sign-in assertions for its own Blueprint for as long as it
runs, which is no more than the agent can do anyway; it cannot take the key. With a
delegated-only setup on macOS the keychain is reachable from inside, under macOS's own
per-item rules, which let a program read the items it or the `security` tool created.

On macOS the contained server also cannot reach any other system service (the clipboard, for
one), cannot listen on a network port, and can signal only itself and what it started. A
delegated sign-in from inside the sandbox therefore uses the device code, not the browser
redirect.

Containment does not limit what the agent can do through Microsoft Graph with its own
permissions. The recipient policy, the sponsor gates and Entra handle that; see
[Security Boundaries](../architecture/security-boundaries.md).

## Settings

| Setting | Values | Effect |
|---|---|---|
| `ENTRABOT_CONTAINMENT` | `auto` (default) | Contain when a sandbox is available; otherwise run uncontained, say so on standard error and record it. |
| | `required` | Refuse to start uncontained (exit code 2). |
| | `off` | Never contain. |
| | `seatbelt`, `bwrap`, `mxc` | Use that sandbox or refuse to start. |
| `ENTRABOT_SANDBOX_EXTRA_HOSTS` | comma-separated host names, `*.example.com` for subdomains | Hosts the proxy also allows. |
| `ENTRABOT_SANDBOX_EXTRA_READ` | paths separated by `:` | Extra read-only paths, for example for a token command that reads files elsewhere. |
| `ENTRABOT_SANDBOX_EXTRA_ENV` | comma-separated variable names | More environment variables to pass on to the contained server, for example one a token command reads. |
| `ENTRABOT_MXC_SHA256` | hex digest | When set, the MXC executor is used only if it matches. |

Put them in `.env` or the MCP host's environment for the server.

## Check it

- `./status.sh` and `./scripts/setup.sh --diagnose` include a **Server containment** line:
  pass when the running server is contained (and by what), warn when it is running
  uncontained, skip when no server is running.
- The `whoami` tool returns `"containment": "seatbelt"` (or `bwrap`, `mxc`, `none`).
- `python -m entrabot.sandbox.selftest` runs a probe inside exactly the sandbox and proxy the
  server gets, without starting the server. It signs in as the agent, reads `GET /me`, and
  confirms that a file in your home directory can't be read, the repository can't be written,
  and a non-Microsoft host can't be reached. It sends nothing and changes nothing.
- While the server runs, `~/.entrabot/runtime/containment.json` records the sandbox, the
  allowed hosts and paths, and the process IDs.

## Refusals

A host the proxy refuses is recorded, one JSON line each, in
`~/.entrabot/runtime/containment-refusals.jsonl`, and logged as
`containment proxy refused <host>:<port>`. Each host the server did reach is recorded once a
run in `~/.entrabot/runtime/containment-connections.jsonl`. The contained server can read
both files but not change them. A refused file access surfaces as
`PermissionError: [Errno 1] Operation not permitted` in the tool's error or the server log.
See [Containment troubleshooting](../troubleshooting/containment.md) for what to do about each.

## Turning it off

Set `ENTRABOT_CONTAINMENT=off` and restart the MCP host. The server then runs with all of your
user account's rights: it can read every file you can (your SSH keys, other projects, browser
data) and connect anywhere. Do this only to rule containment out while troubleshooting, and
turn it back on afterwards. `--diagnose` and `./status.sh` report an uncontained server as a
warning.

## Testing the macOS sandbox in a throwaway Mac

For contributors, on an Apple silicon Mac. `scripts/macvm.sh` makes macOS virtual machines
with [Tart](https://tart.run) (`brew install openai/tools/tart`; Homebrew asks you to trust
that tap first), so the sandbox can be attacked, or an agent set up, without touching the
Mac you work on.

```bash
scripts/macvm.sh up            # create and start a Mac, copy this tree in, install it
scripts/macvm.sh test          # run tests/sandbox in it
scripts/macvm.sh run -- CMD    # run a command in its copy of the tree
scripts/macvm.sh shell         # a shell in it
scripts/macvm.sh down          # stop and delete it (--all: every Mac this script made)
```

- A name after the command makes or picks another Mac (`up 2`, `down 2`); the virtual
  machines are called `entrabot-test-NAME`, and the script touches no other.
- The Mac gets a copy of the working tree without `.env`, `.venv` or the setup state, so no
  credential of your computer goes in. Only the repository is shared with it, read-only, and
  the clipboard is not. Run `scripts/macvm.sh sync` after changing the tree.
- The first `up` downloads the image, about 38 GB on disk; it stays in `~/.tart` after
  `down`, and later Macs are cloned from it in under a minute. `tart prune` removes it.
- `ENTRABOT_MACVM_IMAGE` picks another image, for example
  `ghcr.io/cirruslabs/macos-tahoe-base:latest` for macOS 26. The default is macOS 27.
- Apple lets two macOS virtual machines run at a time.

Run for real on macOS 27.2.1: `up` took 51 seconds once the image was there, the Mac ran
macOS 27.2, `tests/sandbox` passed in it (132 passed), and `down` left no virtual machine.
Not run: an agent set up in such a Mac, and any image but the default.

