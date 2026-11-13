#!/usr/bin/env python3
"""mihomo-compatible HTTP listener for the WorkBuddy subscription bridge.

The upstream project renders a mihomo `config.yaml` for every subscription
node (one HTTP listener per node) and expects a mihomo process on the host to
serve those listeners. Hosts that cannot run mihomo (no GitHub access, no
Docker Hub) can run this instead: it reads the very same rendered config and
serves the same listener endpoints, so the hub's proxy slots keep working.

Behaviour:
  * `listeners:` entries are served as HTTP proxy ports on `listen:port`.
  * `CONNECT host:port` is tunnelled to the listener's node; the node's own
    credentials are attached as Proxy-Authorization (Basic) when it needs them.
  * Plain (absolute-URI) HTTP requests are forwarded the same way.
  * Nodes of type `http`, `https`, `socks5` and `socks5h` are supported.

The config is watched: when the bridge re-renders it (a new subscription, a
different node set, renumbered ports), listeners are opened and closed to
match within one reload interval, without restarting the process. Each new
connection re-reads the config too, so node credentials are always current.

Env:
  WB_SUBBRIDGE_CONFIG  path of the rendered config.yaml
                       (default /opt/workbuddy2api-hub/subbridge-data/config.yaml)
  WB_SUBBRIDGE_HOST    override the listen address of every listener
  WB_SUBBRIDGE_BIND    extra addresses to bind (comma separated), which is how
                       one port can be served on docker0 and on the compose
                       bridge at once
  WB_SUBBRIDGE_RELOAD  config poll interval in seconds (default 2)
"""
import base64
import os
import socket
import socketserver
import struct
import sys
import threading
import time

CONFIG_PATH = os.environ.get(
    "WB_SUBBRIDGE_CONFIG",
    "/opt/workbuddy2api-hub/subbridge-data/config.yaml")
HOST_OVERRIDE = (os.environ.get("WB_SUBBRIDGE_HOST") or "").strip()
BIND_EXTRA = (os.environ.get("WB_SUBBRIDGE_BIND") or "").strip()
try:
    RELOAD_INTERVAL = float(os.environ.get("WB_SUBBRIDGE_RELOAD") or 2.0)
except ValueError:
    RELOAD_INTERVAL = 2.0
if RELOAD_INTERVAL < 0.5:
    RELOAD_INTERVAL = 0.5

READ_LIMIT = 65536


def log(message):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    sys.stdout.flush()


# --------------------------------------------------------------------------
# config parsing
# --------------------------------------------------------------------------
def _strip(value):
    value = str(value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def parse_minimal_yaml(text):
    """Parse the flat, machine-generated shape the bridge renders.

    Only what the bridge emits is supported: `section:` headers followed by
    `- key: value` items whose fields are `key: value` lines.
    """
    section = ""
    items = []
    current = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            current = {}
            items.append(current)
            stripped = stripped[2:].strip()
            if not stripped:
                continue
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = _strip(value)
        if current is None:
            if not value:
                section = key
                items = []
            continue
        if not value and key not in current:
            continue
        current[key] = value
    return section, items


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise RuntimeError("cannot read %s: %s" % (CONFIG_PATH, exc))

    proxies = {}
    listeners = []
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text) or {}
        for item in data.get("proxies") or []:
            if isinstance(item, dict) and item.get("name"):
                proxies[str(item["name"])] = item
        for item in data.get("listeners") or []:
            if isinstance(item, dict) and item.get("port"):
                listeners.append(item)
    except ImportError:
        section, items = parse_minimal_yaml(text)
        if section == "proxies":
            proxies = {i["name"]: i for i in items if i.get("name")}
        elif section == "listeners":
            listeners = items
        else:
            # The file holds both sections; parse it again section by section.
            proxies, listeners = _parse_two_sections(text)
    return proxies, listeners


def _parse_two_sections(text):
    proxies = {}
    listeners = []
    section = ""
    current = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            current = {}
            key, _, value = stripped[2:].partition(":")
            if section == "proxies" and key.strip():
                current["name"] = _strip(value)
                proxies[current["name"]] = current
            elif section == "listeners":
                listeners.append(current)
            stripped = stripped[2:].strip()
            if ":" not in stripped:
                continue
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = _strip(value)
        if current is None:
            if not value:
                section = key
            continue
        current[key] = value
    return proxies, listeners


def node_for(listener, proxies):
    name = str(listener.get("proxy") or "").strip()
    node = proxies.get(name)
    if node is None and len(proxies) == 1:
        node = list(proxies.values())[0]
    return node or {}


# --------------------------------------------------------------------------
# upstream dialing
# --------------------------------------------------------------------------
def socks5_handshake(sock, node, target_host, target_port):
    user = str(node.get("username") or "")
    password = str(node.get("password") or "")
    if user:
        sock.sendall(b"\x05\x01\x02" + b"\x00")
    else:
        sock.sendall(b"\x05\x01\x00")
    reply = sock.recv(2)
    if len(reply) < 2 or reply[0] != 0x05:
        raise OSError("socks5 greeting failed")
    method = reply[1]
    if method == 0x02:
        payload = bytes([0x01, len(user)]) + user.encode() + bytes([len(password)]) + password.encode()
        sock.sendall(payload)
        reply = sock.recv(2)
        if len(reply) < 2 or reply[1] != 0x00:
            raise OSError("socks5 auth failed")
    elif method != 0x00:
        raise OSError("socks5 auth method unsupported")
    host = target_host.encode()
    request = b"\x05\x01\x00\x03" + bytes([len(host)]) + host + struct.pack(">H", target_port)
    sock.sendall(request)
    reply = sock.recv(4)
    if len(reply) < 4 or reply[1] != 0x00:
        raise OSError("socks5 connect failed")
    atyp = reply[3]
    if atyp == 0x01:
        sock.recv(4)
    elif atyp == 0x03:
        length = sock.recv(1)[0]
        sock.recv(length)
    elif atyp == 0x04:
        sock.recv(16)
    sock.recv(2)


def dial_node(node, target_host, target_port):
    kind = str(node.get("type") or "http").lower()
    server = str(node.get("server") or "").strip()
    port = int(node.get("port") or 0)
    if not server or not port:
        raise OSError("node has no server/port")
    sock = socket.create_connection((server, port), timeout=20)
    sock.settimeout(None)
    if kind in ("socks5", "socks5h"):
        socks5_handshake(sock, node, target_host, target_port)
    elif kind in ("http", "https"):
        pass  # the HTTP proxy handshake happens per request
    else:
        raise OSError("unsupported node type: %s" % kind)
    return sock


def auth_header(node):
    user = str(node.get("username") or "")
    password = str(node.get("password") or "")
    if not user and not password:
        return None
    token = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    return "Basic " + token


def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for sock in (a, b):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def forward_plain(client_sock, node, raw_request):
    target = raw_request.split(b" ", 2)[1].decode("latin-1")
    host, _, port = target.split("/", 1)[0].partition(":")
    port = int(port or 80)
    upstream = dial_node(node, host, port)
    request = raw_request
    header = auth_header(node)
    if header and b"proxy-authorization" not in raw_request.lower():
        request = raw_request.replace(b"\r\n\r\n",
                                      ("\r\nProxy-Authorization: %s\r\n\r\n" % header).encode(), 1)
    upstream.sendall(request)
    pump = threading.Thread(target=pipe, args=(upstream, client_sock), daemon=True)
    pump.start()
    pipe(client_sock, upstream)
    pump.join(timeout=5)


def forward_connect(client_sock, node, target):
    host, _, port = target.partition(":")
    port = int(port or 443)
    upstream = dial_node(node, host, port)
    kind = str(node.get("type") or "http").lower()
    if kind in ("http", "https"):
        lines = ["CONNECT %s HTTP/1.1" % target, "Host: %s" % target]
        header = auth_header(node)
        if header:
            lines.append("Proxy-Authorization: %s" % header)
        upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head and len(head) < READ_LIMIT:
            chunk = upstream.recv(4096)
            if not chunk:
                break
            head += chunk
        status = head.split(b"\r\n", 1)[0] if head else b""
        if b" 200" not in status:
            client_sock.sendall(head or b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            upstream.close()
            return
        client_sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    pump = threading.Thread(target=pipe, args=(upstream, client_sock), daemon=True)
    pump.start()
    pipe(client_sock, upstream)
    pump.join(timeout=5)


# --------------------------------------------------------------------------
# listener server
# --------------------------------------------------------------------------
class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(120)
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < READ_LIMIT:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            if not head:
                return
            request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = request_line.split(" ")
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]
            proxies, _listeners = load_config()
            listener = self.server.listener
            node = node_for(listener, proxies)
            if not node:
                log("no node for listener %s" % listener.get("name"))
                return
            if method == "CONNECT":
                forward_connect(client, node, target)
            else:
                forward_plain(client, node, head)
        except Exception as exc:  # noqa: BLE001
            log("relay error: %r" % (exc,))
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass


class ListenerServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    listener = None
    bind_label = ""


def bind_addresses(listener):
    """The addresses one listener is served on.

    The rendered listen address comes first; WB_SUBBRIDGE_HOST overrides it and
    WB_SUBBRIDGE_BIND adds further addresses, which is how a host serves the
    same port on docker0 and on the compose bridge at once.
    """
    listen = str(listener.get("listen") or "127.0.0.1").strip()
    try:
        port = int(listener.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    addresses = []
    if HOST_OVERRIDE:
        addresses.append(HOST_OVERRIDE)
    addresses.append(listen)
    for extra in [x.strip() for x in BIND_EXTRA.split(",") if x.strip()]:
        addresses.append(extra)
    out = []
    for address in addresses:
        if address not in out:
            out.append(address)
    return out, port


def wanted_bindings(listeners):
    """Map (address, port) -> listener for the current render."""
    wanted = {}
    for listener in listeners:
        addresses, port = bind_addresses(listener)
        if not port:
            continue
        for address in addresses:
            wanted[(address, port)] = listener
    return wanted


def describe(listener):
    return "%s -> node %s" % (listener.get("name"), listener.get("proxy"))


def reconcile(servers, wanted):
    """Open and close listeners so the process matches the current render."""
    for key in list(servers):
        if key in wanted:
            continue
        server = servers.pop(key)
        log("closing listener %s on %s (gone from config)"
            % (describe(server.listener), server.bind_label))
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass

    for key, listener in wanted.items():
        address, port = key
        server = servers.get(key)
        if server is not None:
            if server.listener.get("proxy") != listener.get("proxy"):
                log("rebinding listener %s on %s:%s (node changed)"
                    % (listener.get("name"), address, port))
            server.listener = listener
            continue
        try:
            server = ListenerServer((address, port), Handler)
        except OSError as exc:
            log("cannot bind %s:%s (%s)" % (address, port, exc))
            continue
        server.listener = listener
        server.bind_label = "%s:%s" % (address, port)
        servers[key] = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        log("serving listener %s on %s:%s (%s)"
            % (listener.get("name"), address, port, describe(listener)))


def main():
    log("relay starting, config=%s reload=%ss bind_extra=%r"
        % (CONFIG_PATH, RELOAD_INTERVAL, BIND_EXTRA))
    servers = {}
    warned = False
    while True:
        try:
            _proxies, listeners = load_config()
        except RuntimeError as exc:
            if not warned:
                log("config unreadable (%s); keeping current listeners" % exc)
                warned = True
            time.sleep(RELOAD_INTERVAL)
            continue
        warned = False
        try:
            reconcile(servers, wanted_bindings(listeners))
        except Exception as exc:  # noqa: BLE001
            log("reconcile failed: %r" % (exc,))
        time.sleep(RELOAD_INTERVAL)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
