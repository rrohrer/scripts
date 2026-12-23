"""Short-lived Tern screen. The surface document never contains a credential."""

import json
import os
from pathlib import Path
import resource
import select
import socket
import struct
import subprocess
import sys

import tern_sdk as tern
from tern_sdk import ui

ROOT = Path(__file__).resolve().parent


def requester(pid):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    sock.connect(f"\0omp-auth-{os.getuid()}-{pid}")
    peer, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if (peer, uid) != (pid, os.getuid()):
        raise PermissionError
    # Do not offer a credential box for a shell script listening on a lookalike socket.
    proc = Path(f"/proc/{peer}")
    args = (proc / "cmdline").read_bytes().split(b"\0")
    if (not (proc / "exe").samefile("/usr/bin/python3") or args[:2] != [b"/usr/bin/python3", b"-I"]
            or Path(os.fsdecode(args[2])).resolve() not in {ROOT / "askpass", ROOT / "bin/ssh"}):
        raise PermissionError
    return sock


def show(session, surface, sock, req):
    kind = req["kind"]
    approve = kind == "approve"
    confirm = kind in ("approve", "confirm")
    notice = kind == "notice"
    entry = not confirm and not notice
    heading = {"approve": "Run with sudo?", "confirm": "Confirm SSH request", "notice": "SSH verification",
               "sudo": "Authenticate sudo", "ssh": "SSH authentication", "git": "Git authentication"}[kind]
    action = "Allow once" if approve else "Confirm" if confirm else "Submit"
    target = req["target"]
    badge = "REMOTE" if req["remote"] else "SSH" if kind in ("ssh", "confirm", "notice") else "LOCAL"
    body = [ui.row(ui.badge(badge, tone="warning" if req["remote"] else "accent"),
                   ui.text([ui.span(target, "strong")], wrap="char", grow=1), align="center", gap="sm")]
    if req.get("reason"):
        body.append(ui.text([ui.span("Reason  ", "muted"), ui.span(req["reason"])], wrap="char"))
    if req.get("cwd"):
        body.append(ui.text([ui.span("In  ", "muted"), ui.span(req["cwd"], "mono")], wrap="char"))
    if req.get("command"):
        body.append(ui.code(req["command"], wrap=True, numbers=False))
    if req.get("prompt"):
        body.append(ui.text(req["prompt"], wrap="char"))
    if entry:
        body.append(ui.input(key="secret", placeholder="Enter credential", icon="key", secret=True,
                             typeahead=False, cursor=0, aria="Credential"))
        body.append(ui.text([ui.span("Sent to this remote host only. Never enter a local password here."
                                     if req["remote"] else "Sent directly to the requesting program, not to OMP.", "muted")]))
    buttons = [ui.button("Dismiss" if notice else "Cancel", variant="quiet", keys=["esc"], actions={"click": "cancel"})]
    if not notice:
        buttons.append(ui.button(action, variant="primary", keys=["ctrl", "y"] if confirm else ["enter"],
                                 actions={"click": "allow"}))
    # The eye cannot reveal anything: only dots go to the surface.
    if entry:
        surface.stylesheet("private", ".sf.sf-input.secret .sf-in-end { display: none !important; }")
    surface.render(layer=[ui.overlay(ui.col(*body, gap="md", key="body"), key="dialog", head=heading,
                                     icon="shield" if confirm else "lock", meta="OMP", modal=True,
                                     foot=ui.row(*buttons, justify="end", align="center"))])
    field = "layer.dialog.body.secret"
    if entry:
        surface.focus(field)
    value = ""
    cursor = 0
    while not surface.closed and not select.select([sock], [], [], 0)[0]:
        event = session.poll(0.2)
        if isinstance(event, tern.ErrorEvent):
            return None
        if isinstance(event, tern.ActionEvent):
            if event.act == "cancel":
                return None
            if event.act == "allow" and not notice and (confirm or value):
                return "yes" if confirm else value
            continue
        if not isinstance(event, tern.Key):
            continue
        key = event.name
        if key == "escape" or (event.ctrl and key == "c"):
            return None
        if confirm and event.ctrl and key == "y":
            return "yes"
        if key == "enter":
            if entry and value:
                return value
            continue
        if not entry:
            continue
        if event.ctrl and key == "u":
            value, cursor = "", 0
        elif key == "backspace" and cursor:
            value = value[:cursor-1] + value[cursor:]
            cursor -= 1
        elif key == "delete":
            value = value[:cursor] + value[cursor+1:]
        elif key in ("home", "end", "left", "right"):
            cursor = {"home": 0, "end": len(value), "left": max(0, cursor-1), "right": min(len(value), cursor+1)}[key]
        elif event.text and not (event.ctrl or event.alt or event.meta):
            if any(c in event.text for c in "\r\n\0") or len(value.encode()) + len(event.text.encode()) > 1022:
                continue
            value = value[:cursor] + event.text + value[cursor:]
            cursor += len(event.text)
        else:
            continue
        # Even reveal, capture, accessibility, reconnect and session snapshots see only dots.
        surface.send([tern.wire.Ops.text(field, "replace", "•" * len(value)), ["set", field, {"cursor": cursor}]])
    return None


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.pop("TERN_TSP_RECORD", None)
    with requester(int(sys.argv[1])) as sock:
        packet = sock.recv(65536)
        if not packet:
            return  # The requesting command exited during launch.
        req = json.loads(packet)
        session = tern.connect(app="OMP Credentials")
        if not session:
            return
        with session, session.open(mode="screen", role="omp.auth", title="OMP Credentials", font="sans",
                                   keep=False, closable=True) as surface:
            # `split` leaves keyboard focus in the agent. Move it while this
            # isolated PTY is already raw, before showing any password field.
            subprocess.run([os.environ["TERN_EXE"], "focus", os.environ["TERN_PANE"]], check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=3)
            answer = show(session, surface, sock, req)
        if answer is not None:
            sock.sendall(answer.encode())


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        # Peer cancellation, pane close and shutdown all deny the request.
        pass
