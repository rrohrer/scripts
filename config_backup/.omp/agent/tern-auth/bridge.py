"""One credential request, one private pane, no long-lived credential daemon."""

import fcntl
import json
import os
from pathlib import Path
import pwd
import resource
import select
import socket
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
TIMEOUT = 120
LIMIT = 65536


def peer(sock):
    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != os.getuid():
        raise PermissionError
    return pid


def visible(text, multiline=False):
    # Keep command boundaries legible. Never let arbitrary terminal control or
    # bidi formatting from a command or server alter the trusted target line.
    return "".join(c if c.isprintable() or (multiline and c == "\n") else ascii(c)[1:-1] for c in text)


def ask(req, *, remote=None, watch=()):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    pane = os.getenv("TERN_PANE", "")
    if not pane.isdecimal() or not os.getenv("TERN_EXE"):
        sys.exit("OMP authentication requires a Tern session pane.")
    local = f"{pwd.getpwuid(os.getuid()).pw_name}@{socket.gethostname()}"
    target = remote or (os.getenv("OMP_AUTH_DEST") if req["kind"] in ("ssh", "notice", "confirm") else None) or local
    data = {key: visible(req[key], multiline=key == "prompt")
            for key in ("kind", "command", "cwd", "prompt") if req.get(key)}
    data.update(remote=bool(remote), target=visible(target), reason=visible(os.getenv("OMP_AUTH_REASON", "")))
    packet = json.dumps(data, ensure_ascii=False).encode()
    if len(packet) > LIMIT:
        sys.exit("Authorization request too large to display safely.")
    # Never steal focus mid-entry for a second request from the same agent.
    runtime = Path(f"/run/user/{os.getuid()}")
    lock = (runtime if runtime.is_dir() else ROOT.parent) / f"omp-auth-{pane}.lock"
    with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        if select.select(watch, [], [], 0)[0]:
            return None
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            pid = os.getpid()
            listener.bind(f"\0omp-auth-{os.getuid()}-{pid}")
            listener.listen(1)
            # Only the pid is visible to the Tern CLI and in the pane's launch history.
            try:
                subprocess.run([os.environ["TERN_EXE"], "split", pane, "right", "--", "omp-auth-prompt", str(pid)],
                               stdout=subprocess.DEVNULL, check=True, timeout=5)
            except subprocess.SubprocessError:
                sys.exit("Tern could not open a credential pane.")
            if listener not in select.select([listener, *watch], [], [], 5)[0]:
                sys.exit("Tern did not open the credential surface. Check tern plugin list.")
            with listener.accept()[0] as conn:
                proc = Path(f"/proc/{peer(conn)}")
                args = (proc / "cmdline").read_bytes().split(b"\0")
                if (not (proc / "exe").samefile("/usr/bin/python3") or
                        args[1:4] != [b"-IB", os.fsencode(ROOT / "prompt.py"), str(pid).encode()]):
                    raise PermissionError
                conn.sendall(packet)
                if select.select([conn, *watch], [], [], TIMEOUT)[0] == [conn]:
                    return conn.recv(1024) or None
    return None
