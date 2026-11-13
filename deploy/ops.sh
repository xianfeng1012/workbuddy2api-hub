#!/usr/bin/env bash
# Day-to-day helper for a deployed hub.
#   bash ops.sh {status|logs|restart|stop|start|rebuild|health|backup}
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/workbuddy2api-hub}
IMAGE=${WB_IMAGE:-xianfeng1012/workbuddy2api-hub:latest}
PORT=${WB_PORT:-8788}
cd "${APP_DIR}"

case "${1:-}" in
  status)  docker ps --filter name=wb-proxy --format "{{.Names}} {{.Status}} {{.Ports}}" ;;
  logs)    docker logs --tail "${2:-100}" -f wb-proxy ;;
  restart) docker compose restart wb-proxy ;;
  stop)    docker compose stop wb-proxy ;;
  start)   docker compose up -d ;;
  rebuild) docker build -f Dockerfile.fork -t "${IMAGE}" . && docker compose up -d --force-recreate ;;
  health)  curl -s --max-time 15 "http://127.0.0.1:${PORT}/health"; echo ;;
  backup)  ./backup.sh ;;
  *) echo "usage: ops.sh {status|logs|restart|stop|start|rebuild|health|backup}"; exit 2 ;;
esac
