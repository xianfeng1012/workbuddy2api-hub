#!/usr/bin/env bash
# Install the subscription bridge relay and wire the bridge data to the host.
#
#   bash deploy/install_relay.sh
#
# The upstream bridge only renders a mihomo `config.yaml`; a mihomo process on
# the host is expected to serve the rendered listeners. This installs a
# stand-in that serves the same endpoints, so the panel's bridge slots keep
# working on a host that cannot install mihomo.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/workbuddy2api-hub}
HERE=$(cd "$(dirname "$0")" && pwd)
BIND=${WB_SUBBRIDGE_BIND:-172.20.0.1}
SERVICE=wb-subbridge-relay.service

echo "=== 1. 把容器里的订阅桥数据拷到宿主（否则重建容器就丢） ==="
if [ ! -d "${APP_DIR}/subbridge-data" ]; then
  docker cp wb-proxy:/app/subbridge-data "${APP_DIR}/subbridge-data"
fi
ls -la "${APP_DIR}/subbridge-data"

echo
echo "=== 2. 给 compose 补上探测开关与 subbridge-data 卷 ==="
python3 "${HERE}/patch_compose.py" "${APP_DIR}/docker-compose.yml"

echo
echo "=== 3. 重建容器，让新卷生效 ==="
cd "${APP_DIR}"
docker compose up -d 2>&1 | tail -4
sleep 6
docker ps --filter name=wb-proxy --format '{{.Names}}  {{.Status}}'

echo
echo "=== 4. 安装 relay ==="
cp "${HERE}/wb_subbridge_relay.py" "${APP_DIR}/wb_subbridge_relay.py"
cat > "/etc/systemd/system/${SERVICE}" <<UNIT
[Unit]
Description=WorkBuddy subscription bridge relay (mihomo-compatible listener)
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${APP_DIR}/wb_subbridge_relay.py
Environment=WB_SUBBRIDGE_CONFIG=${APP_DIR}/subbridge-data/config.yaml
Environment=WB_SUBBRIDGE_BIND=${BIND}
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "${SERVICE}" >/dev/null
systemctl restart "${SERVICE}"
sleep 3
systemctl --no-pager --full status "${SERVICE}" | head -20

echo
echo "=== 5. 监听端口 ==="
ss -ltnp | grep -E "$(grep -oE 'port: [0-9]+' "${APP_DIR}/subbridge-data/config.yaml" | grep -oE '[0-9]+' | paste -sd'|' -)" || echo "no listener port found"

echo
echo "=== 6. 经 relay 出网 ==="
for host in 172.17.0.1 172.20.0.1; do
  ip=$(curl -s -x "http://${host}:17901" --max-time 25 https://api64.ipify.org || true)
  echo "relay ${host}: exit ip = ${ip:-<none>}"
done
curl -s -x http://172.17.0.1:17901 --max-time 25 https://copilot.tencent.com/ \
  -o /dev/null -w "copilot via relay: %{http_code}\n" || true

echo
echo "=== 7. 网关健康状态 ==="
curl -s --max-time 10 http://127.0.0.1:8788/health; echo
echo "=== done ==="
