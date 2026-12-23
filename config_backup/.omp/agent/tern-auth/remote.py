"""Sent as source to python3 -I over SSH. No remote plugin or retained files."""

import os
from pathlib import Path
import resource
import select
import signal
import socket
import struct
import sys
import tempfile

# Only local askpass children on this host can use the private control channel.
CLIENT = '''import json, socket
from pathlib import Path

def ask(req, *, watch=()):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
        conn.connect(str(Path(__file__).with_name("requests")))
        conn.sendall(json.dumps(req).encode())
        return conn.recv(1024) or None
'''


def relay(client, helper):
    pid, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    proc = Path(f"/proc/{pid}")
    args = (proc / "cmdline").read_bytes().split(b"\0")
    if (uid != os.getuid() or not (proc / "exe").samefile("/usr/bin/python3") or
            args[:2] != [b"/usr/bin/python3", b"-I"] or Path(os.fsdecode(args[2])).resolve() != helper):
        return
    packet = client.recv(65537)
    if not packet or len(packet) > 65536 or b"\n" in packet:
        return
    sys.stdout.buffer.write(packet + b"\n")
    sys.stdout.buffer.flush()
    reply = sys.stdin.buffer.readline(1025)
    if not reply.endswith(b"\n"):
        sys.exit("Lost Tern authentication channel.")
    if reply != b"\n":
        try:
            client.sendall(reply[:-1])
        except BrokenPipeError:
            pass  # This particular consumer was cancelled.


def run(folder, source):
    helper = folder / "askpass"
    helper.write_text(source)
    helper.chmod(0o700)
    (folder / "sudo").symlink_to(helper)
    (folder / "bridge.py").write_text(CLIENT)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(folder / "requests"))
        listener.listen()
        print(folder, flush=True)
        while sys.stdin not in select.select([sys.stdin, listener], [], [])[0]:
            with listener.accept()[0] as client:
                client.settimeout(3)
                relay(client, helper)


resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
for sig in (signal.SIGHUP, signal.SIGTERM):
    signal.signal(sig, lambda *_: sys.exit(1))
with tempfile.TemporaryDirectory(prefix="omp-auth-", dir="/tmp") as folder:
    run(Path(folder), sys.argv[1])
