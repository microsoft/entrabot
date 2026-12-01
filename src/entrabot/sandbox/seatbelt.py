"""The macOS Seatbelt profile for the contained server (``sandbox-exec -f <profile>``).

A filtered ``allow`` beats a plain ``deny`` wherever it is written, so the profile allows by
default, then denies reads under the home directory, ``/Users`` (other users,
``/Users/Shared``), ``/Volumes`` (other disks and data volumes) and the system's folders of
variable data, every write, all network,
every system service and every signal, and then allows back exactly what
:class:`~entrabot.sandbox.policy.ContainmentPolicy` lists:

- reads there only of the repository, the virtual environment and Entrabot's state. The
  folders above those can be looked at (``stat``, so paths resolve) but not listed. The
  system's programs and libraries (``/System``, ``/usr``, ``/Library``, ``/opt``,
  ``/private/etc``) stay readable: Python and its libraries load from there. Its folders of
  variable data do not (:data:`HIDDEN_ROOTS`): ``/private/var`` but for the time-zone data,
  the real ``/tmp``, and the logs, preferences, application support and caches under
  ``/Library``. ``/private/var/folders`` holds this account's own app caches and temporary
  files, outside the home directory;
- writes only to the folders the server writes (logs, audit, data, its temporary folder and
  the sign-in cache) and ``/dev/null``. Not ``~/.entrabot`` itself: the launcher reads its
  settings there outside the sandbox, and attacked for real, a server that could write them
  turned containment off for the next start. A writable folder cannot itself be renamed or
  replaced (it was, with a link to the home directory, before this rule);
- outbound connections only to the launcher's proxy on loopback. Seatbelt cannot filter by
  host name, so host filtering is the proxy's job; DNS is not reachable either. It cannot
  listen: Seatbelt's ``(local ip "localhost:*")`` matches every local address (measured on
  macOS 27: a listener on ``0.0.0.0`` took a connection from the LAN), so a loopback-only
  listener cannot be written. A delegated sign-in therefore uses the device code;
- no system service (``mach-lookup``). Attacked for real on macOS 27, with every service
  reachable a process inside read another program's keychain item through ``securityd``,
  and the clipboard through the pasteboard server. The server itself needs none: measured,
  it starts, reaches Graph through the proxy and runs its tools with all of them denied;
- signals only to itself and to what it started, and no listing of other processes or
  ``proc_pidinfo`` on them.

**Not closed: another process's command line and start-up environment.** Attacked for real,
``sysctl kern.procargs2`` on the launcher gave back the variables the launcher had kept out
of the sandbox, and the same call works on any process of the user's that is not one of
Apple's own programs (a shell, the MCP host). Measured on macOS 27: ``(deny process-info*)``,
``(deny sysctl-read)`` with the name ``kern.procargs2``, with the prefix ``kern.proc``, and
with an allow-list of the few names Python needs, all left it readable; a plain
``(deny sysctl-read)`` stops Python from starting. So a secret in the environment of a
program running as the same user is readable from inside this sandbox. On Linux it is not:
the server has its own process namespace.

**The key store.** For an agent the launcher holds the certificate key
(:mod:`entrabot.sandbox.signer`) and the profile gives no way to the keychain. Only a
delegated-only setup, which keeps its sign-in cache in the keychain, is given
``~/Library/Keychains`` and ``com.apple.SecurityServer`` back (``key_store=True``); there,
what the same Python may open in the keychain is still reachable from inside.

Everything the server starts (a persona-sati token command, for one) inherits the profile.
What it cannot do is have something else start a program for it: opening a file or an app
through Launch Services (``open``) and sending Apple Events to other apps are denied, because
a program started that way runs outside the sandbox.
"""

from __future__ import annotations

import os
from pathlib import Path

from entrabot.sandbox.policy import ContainmentPolicy


def _real(path: Path) -> str:
    # Seatbelt matches resolved paths: /var is /private/var, /tmp is /private/tmp.
    return os.path.realpath(str(path))


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _subpaths(paths: list[Path]) -> str:
    return " ".join(f"(subpath {_quote(_real(path))})" for path in paths)


# Hidden besides the home directory: other users and disks, and the system's folders of
# variable data. /private/var/folders holds this account's own app caches and temporary
# files (attacked for real on macOS 27: 876 of 876 files tried there opened from inside).
HIDDEN_ROOTS: tuple[Path, ...] = (
    Path("/Users"),
    Path("/Volumes"),
    Path("/private/var"),
    Path("/private/tmp"),
    Path("/Library/Logs"),
    Path("/Library/Preferences"),
    Path("/Library/Application Support"),
    Path("/Library/Caches"),
)
# What is needed back from those (measured: the server starts, keeps time in any zone and
# reaches Graph with the first; /bin/sh reads the second to choose its shell, and says
# "Error opening /private/var/select/sh" on every start without it).
SYSTEM_READABLE: tuple[Path, ...] = (
    Path("/private/var/db/timezone"),
    Path("/private/var/select"),
)
# The one service a keychain read needs (measured on macOS 27).
KEY_SERVICE = "com.apple.SecurityServer"


def _parents(paths: list[Path]) -> list[str]:
    found: list[str] = []
    for path in paths:
        for parent in Path(_real(path)).parents:
            if str(parent) not in found:
                found.append(str(parent))
    return found


def profile(
    policy: ContainmentPolicy,
    *,
    proxy_port: int,
    hidden_roots: tuple[Path, ...] | None = None,
    key_store: bool = False,
) -> str:
    home = _real(policy.home)
    readable = [*policy.read_only, *policy.read_write]
    if key_store:
        # The Security framework reads the login keychain file in the client process.
        readable.append(Path(home) / "Library" / "Keychains")
    writable = [*policy.read_write]
    roots = hidden_roots if hidden_roots is not None else (policy.home, *HIDDEN_ROOTS)
    hidden = list(dict.fromkeys(_real(root) for root in roots))
    system = [path for path in SYSTEM_READABLE if hidden_roots is None]
    lookable = " ".join(
        f"(literal {_quote(path)})"
        for path in dict.fromkeys([*hidden, *_parents([*readable, *system])])
    )
    lines = [
        "(version 1)",
        ";; Generated by entrabot.sandbox.seatbelt. Later rules win.",
        "(allow default)",
        "",
        ";; Files: nothing under the home directory, /Users or /Volumes but what is listed.",
        *(f"(deny file-read* (subpath {_quote(path)}))" for path in hidden),
        f"(allow file-read-metadata {lookable})",
        f"(allow file-read* {_subpaths([*readable, *system])})",
        "",
        ";; Writes: Entrabot's own state only.",
        "(deny file-write*)",
        f'(allow file-write* {_subpaths(writable)} (literal "/dev/null"))',
        ";; Inside a writable folder, anything; the folder itself stays what it is. Renamed",
        ";; away and replaced with a link, the next start would make the link's target writable.",
        *(f"(deny file-write* (literal {_quote(_real(path))}))" for path in writable),
        "",
        ";; Network: the launcher's allowlisting proxy only.",
        "(deny network*)",
        f'(allow network-outbound (remote ip "localhost:{int(proxy_port)}"))',
        "",
        ";; No asking the system to start a program (Launch Services: an app it starts runs",
        ";; outside this sandbox), and no scripting other apps with Apple Events.",
        "(deny lsopen)",
        "(deny appleevent-send)",
        "",
        ";; No system service: the key service and the clipboard are reached through these.",
        "(deny mach-lookup)",
        *(
            [f"(allow mach-lookup (global-name {_quote(KEY_SERVICE)}))"]
            if key_store
            else []
        ),
        "",
        ";; Other processes cannot be listed or looked at with proc_pidinfo. (Their command",
        ";; line and environment stay readable by number through sysctl: see the module text.)",
        "(deny process-info*)",
        "(allow process-info* (target self))",
        "",
        ";; Signals: itself and what it started, nothing else of the user's.",
        "(deny signal)",
        "(allow signal (target self))",
        "(allow signal (target children))",
        "",
    ]
    return "\n".join(lines)


def command(profile_path: Path, argv: list[str]) -> list[str]:
    return ["/usr/bin/sandbox-exec", "-f", str(profile_path), *argv]
