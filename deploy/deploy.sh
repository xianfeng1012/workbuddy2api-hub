#!/usr/bin/env bash
# Build and start the hub on this host.
#
#   bash deploy/deploy.sh [/path/to/workbuddy2api-hub-src.tar.gz]
#
# The tarball is a `git archive` of the repository (small, and it does not need
# GitHub to be reachable from the host). It is extracted into $APP_DIR, the
# fork image is built from it, and the compose file is written and started.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/workbuddy2api-hub}
TARBALL=${1:-/tmp/workbuddy2api-hub-src.tar.gz}
IMAGE=${WB_IMAGE:-xianfeng1012/workbuddy2api-hub:latest}
BASE_IMAGE=${BASE_IMAGE:-ghcr.nju.edu.cn/ardeyouxipianyi/workbuddy2api-hub:latest}
PORT=${WB_PORT:-8788}
HERE=$(cd "$(dirname "$0")" && pwd)

echo "=== 1. 解压源码到 ${APP_DIR} ==="
mkdir -p "${APP_DIR}"
tar -xzf "${TARBALL}" -C "${APP_DIR}"
cd "${APP_DIR}"
echo "源码文件数: $(find . -maxdepth 1 -type f | wc -l)"

echo
echo "=== 2. 写 Dockerfile.fork（基底镜像走可用的镜像站） ==="
cat > "${APP_DIR}/Dockerfile.fork" <<EOF
ARG BASE_IMAGE=${BASE_IMAGE}
FROM \${BASE_IMAGE}
WORKDIR /app
COPY wb_*.py dashboard.html ./
LABEL org.opencontainers.image.source="https://github.com/xianfeng1012/workbuddy2api-hub"
LABEL org.opencontainers.image.revision="fork-build"
EOF

echo
echo "=== 3. 构建镜像 ${IMAGE} ==="
docker build -f "${APP_DIR}/Dockerfile.fork" -t "${IMAGE}" "${APP_DIR}" 2>&1 | tail -8

echo
echo "=== 4. 写 docker-compose.yml ==="
cp "${HERE}/docker-compose.yml" "${APP_DIR}/docker-compose.yml"
mkdir -p "${APP_DIR}/accounts" "${APP_DIR}/usage" "${APP_DIR}/subbridge-data"
echo "compose 就位: ${APP_DIR}/docker-compose.yml"

echo
echo "=== 5. 启动 ==="
cd "${APP_DIR}"
WB_IMAGE="${IMAGE}" WB_PORT="${PORT}" docker compose up -d 2>&1 | tail -5
sleep 6
docker ps --filter name=wb-proxy --format '{{.Names}}  {{.Status}}  {{.Ports}}'

echo
echo "=== 6. 健康检查 ==="
curl -s --max-time 15 "http://127.0.0.1:${PORT}/health"; echo

echo
echo "=== 7. 启动日志（API Key 在这里） ==="
docker logs wb-proxy 2>&1 | tail -40
