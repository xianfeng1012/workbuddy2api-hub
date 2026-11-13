#!/usr/bin/env python3
"""Patch the deployed compose file.

Two things are added, both idempotent:

  * the three probe switches (empty by default - empty means "not set", so
    the gateway keeps the upstream defaults);
  * the `subbridge-data` volume, so the rendered subscription survives a
    container rebuild.

Usage:
    python3 patch_compose.py [/opt/workbuddy2api-hub/docker-compose.yml]

The file is backed up to `<path>.bak` before it is rewritten.
"""
import os
import shutil
import sys

PATH = sys.argv[1] if len(sys.argv) > 1 else os.environ.get(
    "WB_COMPOSE", "/opt/workbuddy2api-hub/docker-compose.yml")

ENV_LINES = [
    '      - "WB_EXIT_IP_ENDPOINTS=${WB_EXIT_IP_ENDPOINTS:-}"',
    '      - "WB_GEO_ENDPOINTS=${WB_GEO_ENDPOINTS:-}"',
    '      - "WB_GEO_VIA_PROXY=${WB_GEO_VIA_PROXY:-}"',
]
VOLUME_LINE = "      - ./subbridge-data:/app/subbridge-data"

with open(PATH, encoding="utf-8") as handle:
    text = handle.read()

have_env = "WB_EXIT_IP_ENDPOINTS" in text
have_volume = "subbridge-data:/app/subbridge-data" in text

lines = text.split("\n")
out = []
for line in lines:
    out.append(line)
    if not have_env and line.strip() == "- TZ=Asia/Shanghai":
        out.extend(ENV_LINES)
    if not have_volume and line.strip() == "- ./usage:/app/usage":
        out.append(VOLUME_LINE)

text = "\n".join(out)
shutil.copy2(PATH, PATH + ".bak")
with open(PATH, "w", encoding="utf-8", newline="\n") as handle:
    handle.write(text)

print("compose patched: %s" % PATH)
print("env switches added: %s" % (not have_env))
print("subbridge volume added: %s" % (not have_volume))
