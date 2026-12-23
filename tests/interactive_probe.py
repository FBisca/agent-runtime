"""Run inside a disposable offline guest by test_interactive_client.py; not a test.

The pinned client's only way out is an opaque CONNECT tunnel to a TLS stand-in for the provider,
so only the stand-in, the client's peer, reads a request. One JSON line per case says what reached
the stand-in and what a host passing the bytes through could see. The sign-in is made up.
"""

import fcntl
import http.server
import json
import os
import pty
import select
import signal
import socket
import ssl
import struct
import termios
import threading
import time

REQUESTS, TUNNELS, PROMPTS = [], [], []
BEHAVIOUR = {"next": "whole"}  # how the next model request is answered; then "whole" again
NO_RETRY = {
    "CLAUDE_CODE_MAX_RETRIES": "0",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES": "0",
    "CLAUDE_CODE_DISABLE_HTTPS_AGENT_KEEPING": "1",
}
# name, prompts typed, settings, how the first model request is answered
CASES = (
    ("two-prompts", ["first", "second"], NO_RETRY, "whole"),
    ("rejected", ["first"], NO_RETRY, "401"),
    ("cut-retries-zero", ["first"], {"CLAUDE_CODE_MAX_RETRIES": "0"}, "cut"),
    ("cut", ["first"], NO_RETRY, "cut"),
    ("overloaded", ["first"], NO_RETRY, "529"),
    ("error-event", ["first"], NO_RETRY, "error-event"),
)


def events(*items):
    return b"".join(
        b"event: %s\ndata: %s\n\n" % (item["type"].encode(), json.dumps(item).encode())
        for item in items
    )


def answer(behaviour):
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": []}
    message.update(stop_reason=None, stop_sequence=None, usage=usage)
    text = {"type": "text", "text": ""}
    start = events(
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": text},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "OK"}},
        {"type": "content_block_stop", "index": 0},
    )
    if behaviour == "error-event":
        error = {"type": "overloaded_error", "message": "stand-in"}
        return start + events({"type": "error", "error": error})
    delta = {"stop_reason": "end_turn", "stop_sequence": None}
    return start + events(
        {"type": "message_delta", "delta": delta, "usage": usage}, {"type": "message_stop"}
    )


class Provider(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, data, kind="application/json", sent=None):
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data[:sent])

    def do_GET(self):
        self.reply(404, b"{}")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        if not self.path.startswith("/v1/messages?"):
            return self.reply(404, b"{}")
        behaviour, BEHAVIOUR["next"] = BEHAVIOUR["next"], "whole"
        REQUESTS.append((self.client_address[1], behaviour))
        if behaviour.isdigit():
            error = {"type": "authentication_error" if behaviour == "401" else "overloaded_error"}
            body = {"type": "error", "error": {**error, "message": "stand-in"}}
            return self.reply(int(behaviour), json.dumps(body).encode())
        self.close_connection = behaviour == "cut"
        sent = 200 if behaviour == "cut" else None
        self.reply(200, answer(behaviour), "text/event-stream", sent)


class Hook(Provider):
    """A supported client hook: told of each prompt, and never of the sign-in."""

    def do_POST(self):
        said = json.loads(self.rfile.read(int(self.headers["content-length"])))
        PROMPTS.append(said.get("hook_event_name"))
        self.reply(200, b"{}")


def tunnel(client, provider):
    """Carry one CONNECT as a host would: bytes through, never read."""
    head = b""
    while b"\r\n\r\n" not in head:
        data = client.recv(4096)
        if not data:
            return
        head += data
    if not head.startswith(b"CONNECT api.anthropic.com:443 "):
        client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        return client.close()
    upstream = socket.create_connection(("127.0.0.1", provider))
    record = {"port": upstream.getsockname()[1], "closed_by": None}
    TUNNELS.append(record)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    other = {client: upstream, upstream: client}
    while not record["closed_by"]:
        for side in select.select([client, upstream], [], [])[0]:
            try:
                data = side.recv(65536)
                other[side].sendall(data)
            except OSError:
                data = b""
            if not data:
                record["closed_by"] = "client" if side is client else "provider"
                break
    client.close()
    upstream.close()


def serve(port, handler, context=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.handle_error = lambda *_: None
    if context:
        server.socket = context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def stand_in():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/exp/certificate.pem", "/exp/key.pem")
    provider = serve(0, Provider, context)
    serve(3129, Hook)
    listener = socket.create_server(("127.0.0.1", 3128))

    def accept():
        while True:
            connection = listener.accept()[0]
            threading.Thread(target=tunnel, args=(connection, provider), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()


def configuration(folder):
    os.makedirs(folder)
    os.makedirs("/tmp/work", exist_ok=True)
    credentials = {
        "accessToken": "sk-ant-oat01-synthetic",
        "refreshToken": "sk-ant-ort01-synthetic",
        "expiresAt": int((time.time() + 36000) * 1000),
        "scopes": ["user:inference", "user:profile"],
        "subscriptionType": "max",
    }
    account = {"emailAddress": "a@example.invalid", "organizationUuid": "0", "accountUuid": "1"}
    trusted = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    state = {"oauthAccount": account, "hasCompletedOnboarding": True, "theme": "dark"}
    state["projects"] = {"/tmp/work": trusted}
    with open(folder + "/.credentials.json", "w") as file:
        json.dump({"claudeAiOauth": credentials}, file)
    with open(folder + "/.claude.json", "w") as file:
        json.dump(state, file)


def command():
    hook = [{"hooks": [{"type": "http", "url": "http://127.0.0.1:3129/"}]}]
    settings = {"hooks": {"UserPromptSubmit": hook}}
    return (
        ["claude", "--settings", json.dumps(settings), "--tools", "", "--strict-mcp-config"]
        + ["--setting-sources", "", "--disable-slash-commands", "--permission-mode", "dontAsk"]
        + ["--model", "claude-sonnet-5-5"]
    )


def watch(terminal, quiet, limit):
    """Drain the terminal until nothing new has left the client for `quiet` seconds."""
    start = last = time.monotonic()
    seen = 0
    while time.monotonic() - start < limit and time.monotonic() - last < quiet:
        if select.select([terminal], [], [], 0.2)[0]:
            try:
                os.read(terminal, 65536)
            except OSError:
                return
        if len(REQUESTS) + len(TUNNELS) != seen:
            seen, last = len(REQUESTS) + len(TUNNELS), time.monotonic()


def converse(name, prompts, settings):
    """Type `prompts` into the native client's own terminal interface."""
    configuration("/tmp/" + name)
    environment = {
        "HOME": "/tmp",
        "CLAUDE_CONFIG_DIR": "/tmp/" + name,
        "PATH": "/usr/local/bin:/usr/bin:/bin:/client",
        "TERM": "xterm-256color",
        "HTTPS_PROXY": "http://127.0.0.1:3128",
        "NO_PROXY": "127.0.0.1",
        "NODE_EXTRA_CA_CERTS": "/exp/certificate.pem",  # the stand-in's, as the peer under test
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",  # its own model request
        "DISABLE_AUTOUPDATER": "1",
        **settings,
    }
    child, terminal = pty.fork()
    if not child:
        os.chdir("/tmp/work")
        os.execve("/client/claude", command(), environment)
    fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
    watch(terminal, 3, 15)
    for prompt in prompts:
        os.write(terminal, prompt.encode())
        watch(terminal, 1, 1)
        os.write(terminal, b"\r")
        watch(terminal, 6, 30)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    time.sleep(0.3)  # the tunnels learn of the client's end


def main():
    stand_in()
    for name, prompts, settings, first in CASES:
        del REQUESTS[:], TUNNELS[:], PROMPTS[:]
        BEHAVIOUR["next"] = first
        converse(name, prompts, settings)
        ports = [record["port"] for record in TUNNELS]
        carried = [ports.index(port) for port, _ in REQUESTS]
        closed_by = [TUNNELS[at]["closed_by"] for at in carried]
        seen = {"case": name, "prompts": PROMPTS.count("UserPromptSubmit")}
        print(json.dumps({**seen, "tunnels": carried, "closed_by": closed_by}), flush=True)


main()
