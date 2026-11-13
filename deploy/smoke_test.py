#!/usr/bin/env python3
"""End-to-end smoke test for a deployed hub.

    python3 deploy/smoke_test.py

Checks, in order:
  1. GET /health
  2. GET /v1/models with the launcher key
  3. POST /v1/chat/completions - a real request that has to come back with a
     real model reply
  4. the container log line that names the exit the traffic went through

The launcher key is read from the deployed accounts/settings.json, so the
script never carries a credential. The panel password is only needed for the
proxy-slot part and comes from WB_PANEL_PASSWORD.
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("WB_BASE", "http://127.0.0.1:8788").rstrip("/")
ACCOUNTS_DIR = os.environ.get("WB_ACCOUNTS_DIR", "/opt/workbuddy2api-hub/accounts")
PANEL_PASSWORD = os.environ.get("WB_PANEL_PASSWORD", "")
CHAT_MODEL = os.environ.get("WB_CHAT_MODEL", "")
PROMPT = os.environ.get("WB_SMOKE_PROMPT", "回复两个字：收到")


def call(path, method="GET", payload=None, headers=None, timeout=180):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, repr(exc)


def launcher_key():
    path = os.path.join(ACCOUNTS_DIR, "settings.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("launcher_key", "")
    except Exception:  # noqa: BLE001
        return ""


def container_logs():
    try:
        out = subprocess.run(["docker", "logs", "--tail", "200", "wb-proxy"],
                             capture_output=True, text=True, timeout=60)
        return (out.stdout or "") + (out.stderr or "")
    except Exception:  # noqa: BLE001
        return ""


failures = []


def check(name, ok, detail=""):
    print("%-28s %s %s" % (name, "OK" if ok else "FAIL", detail))
    if not ok:
        failures.append(name)


print("base:", BASE)

status, body = call("/health")
health = {}
try:
    health = json.loads(body)
except Exception:  # noqa: BLE001
    pass
check("/health", status == 200 and health.get("ok") is True,
      "status=%s realm=%s accounts=%s ready=%s" % (
          status, health.get("realm"), health.get("accounts"),
          health.get("accounts_ready_current_realm", health.get("accounts_ready"))))

key = launcher_key()
check("launcher key found", bool(key), "accounts/settings.json")

models = []
if key:
    status, body = call("/v1/models", headers={"Authorization": "Bearer " + key})
    try:
        models = json.loads(body).get("data", [])
    except Exception:  # noqa: BLE001
        models = []
    check("/v1/models", status == 200 and bool(models), "status=%s models=%d" % (status, len(models)))

if not CHAT_MODEL and models:
    for wanted in ("deepseek-v4.1-flash", "hy3", "gpt-4o-mini"):
        match = [m for m in models if wanted in str(m.get("id", ""))]
        if match:
            CHAT_MODEL = str(match[0].get("id"))
            break

reply = ""
if key and CHAT_MODEL:
    status, body = call("/v1/chat/completions", "POST", {
        "model": CHAT_MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
    }, headers={"Authorization": "Bearer " + key}, timeout=240)
    try:
        reply = json.loads(body)["choices"][0]["message"]["content"]
    except Exception:  # noqa: BLE001
        reply = ""
    check("chat/completions", status == 200 and bool(reply.strip()),
          "model=%s status=%s reply=%r" % (CHAT_MODEL, status, reply[:60]))

logs = container_logs()
lines = [line for line in logs.splitlines() if "chat done" in line]
last = lines[-1] if lines else ""
check("log names the exit", bool(last), last[-160:] if last else "no 'chat done' line")
match = re.search(r"egress=(\S+)", last)
if match:
    check("egress is a proxy", match.group(1) not in ("direct", ""),
          "egress=%s" % match.group(1))

if PANEL_PASSWORD:
    status, body = call("/panel/login", "POST", {"password": PANEL_PASSWORD})
    token = ""
    try:
        token = json.loads(body).get("token", "")
    except Exception:  # noqa: BLE001
        pass
    check("/panel/login", status == 200 and bool(token), "status=%s" % status)
    if token:
        status, body = call("/proxy/slots", headers={"X-Panel-Token": token})
        slots = []
        try:
            slots = json.loads(body).get("slots", [])
        except Exception:  # noqa: BLE001
            pass
        check("/proxy/slots", status == 200, "slots=%s" % [
            {k: s.get(k) for k in ("id", "enabled", "bound", "ip")} for s in slots])

print()
if failures:
    print("SMOKE FAILED: %s" % ", ".join(failures))
    sys.exit(1)
print("SMOKE PASSED")
