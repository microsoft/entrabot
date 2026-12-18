"""Profile and command generation for the two OS sandboxes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from entrabot.sandbox import bwrap, dbusproxy, seatbelt
from entrabot.sandbox.policy import ContainmentPolicy


def _policy(tmp_path: Path) -> ContainmentPolicy:
    home = tmp_path / "home"
    return ContainmentPolicy(
        home=home,
        # The running interpreter's environment, as the real policy has it: the enforcement
        # tests start it inside the sandbox, and it may sit on /Volumes.
        read_only=(tmp_path / "repo", tmp_path / "repo" / ".venv", Path(sys.prefix)),
        read_write=(home / ".entrabot", home / "Library" / "Caches" / "entrabot"),
        temp_dir=home / ".entrabot" / "tmp",
        allowed_hosts=("graph.microsoft.com",),
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths; Windows is not contained")
class TestSeatbeltProfile:
    def test_denies_home_writes_and_network_then_allows_back_only_the_policy(
        self, tmp_path: Path
    ) -> None:
        text = seatbelt.profile(_policy(tmp_path), proxy_port=54321)
        home = os.path.realpath(tmp_path / "home")
        order = [
            text.index("(allow default)"),
            text.index(f'(deny file-read* (subpath "{home}"))'),
            text.index("(allow file-read* "),
            text.index("(deny file-write*)"),
            text.index("(allow file-write* "),
            text.index("(deny network*)"),
            text.index('(allow network-outbound (remote ip "localhost:54321"))'),
        ]
        assert order == sorted(order)  # Seatbelt: the last matching rule wins
        allow_write = next(
            line for line in text.splitlines() if line.startswith("(allow file-write*")
        )
        assert os.path.realpath(tmp_path / "repo") not in allow_write
        assert os.path.realpath(tmp_path / "home" / ".entrabot") in allow_write
        assert "Keychains" not in text  # the launcher holds the key

    def test_system_services_are_denied_and_none_is_allowed_back(self, tmp_path: Path) -> None:
        # Attacked for real on macOS 27: with every Mach service reachable, a process inside
        # read another program's keychain item (through securityd) and the clipboard.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        assert text.index("(deny mach-lookup)") > text.index("(allow default)")
        assert "(allow mach-lookup" not in text

    def test_the_key_store_is_reachable_only_when_asked_for(self, tmp_path: Path) -> None:
        # A delegated-only setup keeps its sign-in cache in the keychain (MSAL).
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1, key_store=True)
        home = os.path.realpath(tmp_path / "home")
        assert f"{home}/Library/Keychains" in text
        allow = '(allow mach-lookup (global-name "com.apple.SecurityServer"))'
        assert text.index(allow) > text.index("(deny mach-lookup)")
        assert text.count("(allow mach-lookup") == 1

    def test_a_writable_folder_cannot_itself_be_replaced(self, tmp_path: Path) -> None:
        # Run for real on macOS 27: a process inside renamed a writable folder and put a
        # link to the home directory in its place; the next start would have resolved the
        # link and made the home directory writable.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        allow = text.index("(allow file-write* ")
        for folder in _policy(tmp_path).read_write:
            deny = f'(deny file-write* (literal "{os.path.realpath(folder)}"))'
            assert text.index(deny) > allow

    def test_other_processes_cannot_be_looked_at(self, tmp_path: Path) -> None:
        # Attacked for real on macOS 27: a process inside listed 877 processes and read the
        # launcher's path. The rules stop listing and proc_pidinfo. They do NOT stop
        # sysctl kern.procargs2 on a process whose number is guessed: no Seatbelt rule tried
        # did (see the module's text), so that stays a documented limit.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        order = [
            text.index("(allow default)"),
            text.index("(deny process-info*)"),
            text.index("(allow process-info* (target self))"),
        ]
        assert order == sorted(order)

    def test_it_cannot_listen(self, tmp_path: Path) -> None:
        # Seatbelt's (local ip "localhost:*") matches every local address: measured on
        # macOS 27, a listener bound to 0.0.0.0 took a connection from the LAN.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        assert "network-bind" not in text
        assert "network-inbound" not in text

    def test_it_can_signal_only_itself_and_what_it_started(self, tmp_path: Path) -> None:
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        order = [
            text.index("(deny signal)"),
            text.index("(allow signal (target self))"),
            text.index("(allow signal (target children))"),
        ]
        assert order == sorted(order)

    @pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
    def test_services_listening_and_signals_are_refused_for_real(self, tmp_path: Path) -> None:
        policy = _policy(tmp_path)
        for path in (*policy.read_only, *policy.read_write):
            path.mkdir(parents=True, exist_ok=True)
        profile = tmp_path / "p.sb"
        profile.write_text(seatbelt.profile(policy, proxy_port=9, hidden_roots=(policy.home,)))
        victim = subprocess.Popen(["/bin/sleep", "60"])
        probe = (
            "import os,signal,socket,subprocess,sys\n"
            "def t(f):\n"
            "  try: return 'ok' if f() in (None, 0) else 'deny'\n"
            "  except Exception: return 'deny'\n"
            "def listen(a):\n"
            "  s=socket.socket(); s.bind((a,0)); s.listen(1)\n"
            "def child():\n"
            "  p=subprocess.Popen(['/bin/sleep','30']); p.terminate(); p.wait()\n"
            "def list_processes():\n"
            "  import ctypes\n"
            "  libproc=ctypes.CDLL('/usr/lib/libproc.dylib')\n"
            "  return 0 if libproc.proc_listallpids(None,0) > 1 else 1\n"
            "state=sys.argv[2]\n"
            "def swap():\n"
            "  os.rename(state, state+'.old'); os.symlink('/', state)\n"
            "def settings():\n"
            "  with open(os.path.dirname(state)+'/global.env','w') as f:\n"
            "    f.write('ENTRABOT_CONTAINMENT=off')\n"
            "print(t(list_processes), t(swap), t(settings),"
            " t(lambda: open(state+'/w','w').close()))\n"
            "print(t(lambda: subprocess.run(['/usr/bin/security','list-keychains'],"
            "capture_output=True,timeout=20).returncode),"
            " t(lambda: subprocess.run(['/usr/bin/pbpaste'],capture_output=True,"
            "timeout=20).returncode),"
            " t(lambda: listen('127.0.0.1')), t(lambda: listen('0.0.0.0')),"
            " t(lambda: os.kill(int(sys.argv[1]), signal.SIGTERM)), t(child))\n"
        )
        try:
            result = subprocess.run(
                seatbelt.command(
                    profile,
                    [sys.executable, "-I", "-c", probe, str(victim.pid), str(policy.read_write[0])],
                ),
                capture_output=True,
                text=True,
                timeout=60,
            )
            # Listing the user's processes, replacing a writable folder, a file beside the
            # writable folders (where the launcher's settings are): refused. A file in a
            # writable folder: allowed. Then services, listening and signals.
            assert result.stdout.split() == [
                *["deny", "deny", "deny", "ok"],
                *["deny", "deny", "deny", "deny", "deny", "ok"],
            ], result.stderr
            assert not Path(str(policy.read_write[0]) + ".old").exists()
            assert victim.poll() is None, "a process outside the sandbox was signalled"
        finally:
            victim.kill()
            victim.wait()

    def test_starting_programs_outside_and_scripting_other_apps_are_denied(
        self, tmp_path: Path
    ) -> None:
        # Run for real on macOS 27: from inside, "open -a Calculator" started an app, and an
        # app started by Launch Services runs outside the sandbox.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        for rule in ("(deny lsopen)", "(deny appleevent-send)"):
            assert text.index(rule) > text.index("(allow default)")

    @pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
    def test_launch_services_refuses_the_contained_process(self, tmp_path: Path) -> None:
        policy = _policy(tmp_path)
        for path in (*policy.read_only, *policy.read_write):
            path.mkdir(parents=True, exist_ok=True)
        profile = tmp_path / "p.sb"
        profile.write_text(seatbelt.profile(policy, proxy_port=9, hidden_roots=(policy.home,)))
        result = subprocess.run(
            seatbelt.command(profile, ["/usr/bin/open", "-g", "-j", "-a", "Calculator"]),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode != 0, result.stdout + result.stderr

    def test_the_systems_own_data_folders_are_hidden_too(self, tmp_path: Path) -> None:
        # Attacked for real on macOS 27: /private/var/folders holds the account's own app
        # caches and temporary files, outside the home directory, and 876 of 876 files tried
        # there could be opened from inside. Python needs only the time-zone data.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        allow = text.index("(allow file-read* ")
        for root in (
            "/private/var",
            "/private/tmp",
            "/Library/Logs",
            "/Library/Preferences",
            "/Library/Application Support",
            "/Library/Caches",
        ):
            assert text.index(f'(deny file-read* (subpath "{root}"))') < allow
        assert '(subpath "/private/var/db/timezone")' in text[allow:]
        assert '(subpath "/private/var/select")' in text[allow:]

    @pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
    def test_the_accounts_caches_and_the_real_tmp_cannot_be_read_for_real(
        self, tmp_path: Path
    ) -> None:
        import tempfile

        policy = _policy(tmp_path)
        for path in (*policy.read_only, *policy.read_write):
            path.mkdir(parents=True, exist_ok=True)
        profile = tmp_path / "p.sb"
        profile.write_text(seatbelt.profile(policy, proxy_port=9))
        # tmp_path is under /private/var/folders: beside the policy's folders, not in them.
        (tmp_path / "another-apps-cache.txt").write_text("private")
        with tempfile.NamedTemporaryFile("w", dir="/private/tmp", suffix=".txt") as real_tmp:
            real_tmp.write("private")
            real_tmp.flush()
            probe = (
                "import sys,datetime,zoneinfo\n"
                "def t(f):\n"
                "  try: f(); return 'ok'\n"
                "  except Exception: return 'deny'\n"
                "print(t(lambda: open(sys.argv[1]).read()), t(lambda: open(sys.argv[2]).read()),"
                " t(lambda: open('/private/var/log/system.log','rb').read(1)),"
                " t(lambda: datetime.datetime.now(zoneinfo.ZoneInfo('Europe/Berlin'))),"
                " t(lambda: open(sys.argv[3]+'/w','w').close()))\n"
                "import subprocess\n"
                "print(repr(subprocess.run(['/bin/sh','-c','true'],capture_output=True).stderr))\n"
            )
            result = subprocess.run(
                seatbelt.command(
                    profile,
                    [
                        sys.executable,
                        "-I",
                        "-c",
                        probe,
                        str(tmp_path / "another-apps-cache.txt"),
                        real_tmp.name,
                        str(policy.read_write[0]),
                    ],
                ),
                capture_output=True,
                text=True,
                timeout=30,
            )
        # /bin/sh starts without a complaint about /private/var/select/sh.
        assert result.stdout.split() == ["deny", "deny", "deny", "ok", "ok", "b''"], result.stderr

    def test_reads_are_also_denied_under_users_and_volumes(self, tmp_path: Path) -> None:
        # Other volumes (an external disk, a second data volume holding other projects) and
        # other users' folders are outside the home directory but just as private.
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        for root in ("/Users", "/Volumes"):
            deny = text.index(f'(deny file-read* (subpath "{os.path.realpath(root)}"))')
            assert deny < text.index("(allow file-read* ")

    def test_parents_of_allowed_paths_can_be_looked_at_but_not_listed(self, tmp_path: Path) -> None:
        text = seatbelt.profile(_policy(tmp_path), proxy_port=1)
        repo = Path(os.path.realpath(tmp_path / "repo"))
        for parent in repo.parents:
            assert f'(literal "{parent}")' in text
        metadata = next(
            line for line in text.splitlines() if line.startswith("(allow file-read-metadata")
        )
        assert "subpath" not in metadata

    def test_paths_are_quoted(self, tmp_path: Path) -> None:
        policy = _policy(tmp_path)
        odd = ContainmentPolicy(
            home=policy.home,
            read_only=(Path('/Volumes/Example Disk/x"y'),),
            read_write=policy.read_write,
            temp_dir=policy.temp_dir,
            allowed_hosts=policy.allowed_hosts,
        )
        text = seatbelt.profile(odd, proxy_port=1)
        assert '(subpath "/Volumes/Example Disk/x\\"y")' in text

    @pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
    def test_the_profile_compiles_and_is_enforced(self, tmp_path: Path) -> None:
        policy = _policy(tmp_path)
        for path in (*policy.read_only, *policy.read_write):
            path.mkdir(parents=True, exist_ok=True)
        (tmp_path / "home" / "secret.txt").write_text("secret")
        (tmp_path / "repo" / "code.py").write_text("x")
        profile = tmp_path / "p.sb"
        profile.write_text(seatbelt.profile(policy, proxy_port=9))
        probe = (
            "import socket,sys\n"
            "home,repo,state=sys.argv[1:4]\n"
            "def t(f):\n"
            "  try: f(); return 'ok'\n"
            "  except Exception: return 'deny'\n"
            "print(t(lambda: open(home+'/secret.txt').read()),"
            " t(lambda: open(repo+'/code.py').read()),"
            " t(lambda: open(state+'/w','w').write('x')),"
            " t(lambda: open(repo+'/w','w').write('x')),"
            " t(lambda: socket.create_connection(('1.1.1.1',443),timeout=3)))\n"
        )
        result = subprocess.run(
            seatbelt.command(
                profile,
                [
                    sys.executable,
                    "-I",
                    "-c",
                    probe,
                    str(tmp_path / "home"),
                    str(tmp_path / "repo"),
                    str(tmp_path / "home" / ".entrabot"),
                ],
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.stdout.split() == ["deny", "ok", "ok", "deny", "deny"], result.stderr

    @pytest.mark.skipif(not Path("/usr/bin/sandbox-exec").exists(), reason="macOS only")
    def test_a_hidden_root_outside_home_is_enforced(self, tmp_path: Path) -> None:
        policy = _policy(tmp_path)
        for path in (*policy.read_only, *policy.read_write):
            path.mkdir(parents=True, exist_ok=True)
        other = tmp_path / "other-volume"
        other.mkdir()
        (other / "private.txt").write_text("private")
        (tmp_path / "repo" / "code.py").write_text("x")
        profile = tmp_path / "p.sb"
        profile.write_text(
            seatbelt.profile(policy, proxy_port=9, hidden_roots=(policy.home, other))
        )
        probe = (
            "import os,sys\n"
            "other,repo=sys.argv[1:3]\n"
            "def t(f):\n"
            "  try: f(); return 'ok'\n"
            "  except Exception: return 'deny'\n"
            "print(t(lambda: open(other+'/private.txt').read()), t(lambda: os.listdir(other)),"
            " t(lambda: open(repo+'/code.py').read()), t(lambda: os.path.realpath(repo)))\n"
        )
        result = subprocess.run(
            seatbelt.command(
                profile,
                [sys.executable, "-I", "-c", probe, str(other), str(tmp_path / "repo")],
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.stdout.split() == ["deny", "deny", "ok", "ok"], result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths; Windows is not contained")
class TestBwrapCommand:
    def _command(self, tmp_path: Path, **kwargs: object) -> list[str]:
        return bwrap.command(
            _policy(tmp_path),
            bwrap="/usr/bin/bwrap",
            proxy_socket=Path("/tmp/eb/p.sock"),
            proxy_port=41000,
            inner_argv=["/venv/bin/python", "-m", "entrabot.mcp_server"],
            **kwargs,  # type: ignore[arg-type]
        )

    def test_shape(self, tmp_path: Path) -> None:
        argv = self._command(tmp_path)
        joined = " ".join(argv)
        for flag in (
            "--die-with-parent",
            "--new-session",
            "--unshare-net",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
        ):
            assert flag in argv
        assert f"--ro-bind-try {tmp_path / 'repo'} {tmp_path / 'repo'}" in joined
        assert f"--bind-try {tmp_path / 'home' / '.entrabot'}" in joined
        assert f"--ro-bind /tmp/eb/p.sock {bwrap.PROXY_SOCKET_INSIDE}" in joined
        tail = argv[argv.index("--") + 1 :]
        assert tail[:3] == ["/venv/bin/python", "-m", "entrabot.sandbox.bridge"]
        assert tail[-3:] == ["/venv/bin/python", "-m", "entrabot.mcp_server"]

    def test_the_host_root_is_never_mounted(self, tmp_path: Path) -> None:
        # Run for real on Ubuntu 24.04: with "--ro-bind / /" the server reached the user's
        # systemd over /run/user/<uid>/bus (a read-only mount does not stop connect() on a
        # Unix socket) and had it run a command outside the sandbox. Only named system
        # folders are mounted, so /run, /home, /mnt, /media, /var and /root do not exist.
        argv = self._command(tmp_path)
        binds = [
            (argv[i + 1], argv[i + 2])
            for i, flag in enumerate(argv)
            if flag in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try")
        ]
        sources = {source for source, _ in binds}
        assert "/" not in sources
        policy = _policy(tmp_path)
        # What the policy names is mounted wherever it is; nothing else is.
        sources -= {str(path) for path in (*policy.read_only, *policy.read_write)}
        sources -= {"/tmp/eb/p.sock"}
        for hidden in ("/run", "/home", "/mnt", "/media", "/var", "/root", "/srv", "/sys"):
            assert not any(
                source == hidden or source.startswith(hidden + "/") for source in sources
            ), hidden
        assert {"/usr", "/etc"} <= sources

    def test_the_root_ends_read_only(self, tmp_path: Path) -> None:
        # Without the host root, "/" is bubblewrap's own tmpfs: writable unless remounted.
        argv = self._command(tmp_path)
        boundary = argv.index("--")
        remount = max(i for i, flag in enumerate(argv[:boundary]) if flag == "--remount-ro")
        assert argv[remount + 1] == "/"
        last_mount = max(
            i
            for i, flag in enumerate(argv[:boundary])
            if flag in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try", "--tmpfs", "--dir")
        )
        assert remount > last_mount

    def test_the_session_bus_is_never_mounted_raw(self, tmp_path: Path) -> None:
        # The session bus carries systemd, portals and every desktop service. The server gets
        # the socket of a filtering proxy (entrabot.sandbox.dbusproxy) or no bus at all.
        without = self._command(tmp_path)
        mounts = without[: without.index("--")]
        assert bwrap.DBUS_SOCKET_INSIDE not in mounts
        assert not any(item.startswith("/run/") for item in mounts)
        with_proxy = self._command(tmp_path, dbus_proxy_socket=Path("/tmp/eb/dbus.sock"))
        joined = " ".join(with_proxy)
        assert f"--ro-bind /tmp/eb/dbus.sock {bwrap.DBUS_SOCKET_INSIDE}" in joined

    def test_no_capabilities_and_no_namespaces_of_its_own(self, tmp_path: Path) -> None:
        # A process that can make a user namespace can make a mount namespace in it and
        # rearrange what it sees. Flatpak closes this the same two ways: the flag, and the
        # system-call filter for a bubblewrap too old to have the flag.
        argv = self._command(tmp_path, disable_userns=True, seccomp_fd=9)
        joined = " ".join(argv[: argv.index("--")])
        assert "--unshare-user" in argv and "--disable-userns" in argv
        assert "--cap-drop ALL" in joined
        assert "--seccomp 9" in joined
        older = self._command(tmp_path)
        assert "--disable-userns" not in older and "--seccomp" not in older
        assert "--unshare-user" in older and "--cap-drop ALL" in " ".join(older)

    def test_links_of_a_merged_usr_stay_links(self, tmp_path: Path) -> None:
        # On a merged-/usr system /bin is a link to usr/bin. Mounting the link would mount
        # its target a second time; the same link is made inside instead.
        argv = self._command(tmp_path, system_links={"/bin": "usr/bin", "/lib64": "usr/lib64"})
        joined = " ".join(argv)
        assert "--symlink usr/bin /bin" in joined and "--symlink usr/lib64 /lib64" in joined
        assert "--ro-bind-try /bin /bin" not in joined
        assert "--ro-bind-try /usr /usr" in joined

    def test_the_interpreters_own_folder_is_mounted_read_only(self, tmp_path: Path) -> None:
        # A Python outside /usr (pyenv, Homebrew, /opt) would otherwise not start.
        argv = self._command(tmp_path, system_paths=(Path("/opt/python3.13"),))
        assert "--ro-bind-try /opt/python3.13 /opt/python3.13" in " ".join(argv)


class TestDbusProxyCommand:
    def test_filters_and_allows_only_the_key_store(self) -> None:
        # The command is only ever run on Linux; str() keeps the comparison right on Windows.
        socket_path = Path("/tmp/eb/d.sock")
        argv = dbusproxy.command(
            "/usr/bin/xdg-dbus-proxy", "unix:path=/run/user/1000/bus", socket_path, 7
        )
        assert argv[:4] == [
            "/usr/bin/xdg-dbus-proxy",
            "--fd=7",
            "unix:path=/run/user/1000/bus",
            str(socket_path),
        ]
        assert "--filter" in argv
        rules = [item for item in argv[4:] if item != "--filter"]
        assert rules and all(rule.startswith("--talk=") for rule in rules)
        assert "--talk=org.freedesktop.secrets" in rules
        # Nothing that reaches systemd, the portals or the bus at large.
        assert not any("systemd" in rule or "portal" in rule or "*" in rule for rule in rules)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix socket")
def test_the_bridge_forwards_a_loopback_port_to_the_proxy_socket() -> None:
    import socket
    import tempfile
    import threading

    from entrabot.sandbox.bridge import serve

    path = Path(tempfile.mkdtemp(prefix="eb", dir="/tmp")) / "u.sock"
    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    upstream.bind(str(path))
    upstream.listen(1)

    def echo() -> None:
        conn, _ = upstream.accept()
        conn.sendall(b"via-unix:" + conn.recv(64))
        conn.close()

    threading.Thread(target=echo, daemon=True).start()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    threading.Thread(target=serve, args=(listener, str(path)), daemon=True).start()
    with socket.create_connection(listener.getsockname(), timeout=5) as client:
        client.sendall(b"hello")
        assert client.recv(64) == b"via-unix:hello"
    listener.close()
    upstream.close()
