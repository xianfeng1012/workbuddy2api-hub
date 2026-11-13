# 部署与运维脚本（fork 版）· Deployment & Ops Scripts

本目录把「在一台受网络限制的国内服务器上跑起 workbuddy2api-hub，并让账号流量真正走出口代理」的全过程脚本化。

> This folder turns "run workbuddy2api-hub on a host whose network blocks GitHub / Docker Hub, and route account traffic through an exit proxy" into a repeatable set of scripts.

## 目录内容 / What is here

| 文件 | 作用 / Purpose |
| --- | --- |
| `Dockerfile.fork` | 用官方预编译镜像当基底、用本仓源码覆盖 `/app`，构建属于本 fork 的镜像 |
| `docker-compose.yml` | 生产 compose：8788 端口、`accounts/` 与 `usage/` 持久化、`subbridge-data/` 持久化 |
| `deploy.sh` | 一键：解压源码 → 构建镜像 → 写 compose → 启动 → 打印健康状态与日志 |
| `patch_compose.py` | 幂等地给已部署的 compose 补上三组探测开关与 `subbridge-data` 卷 |
| `install_relay.sh` | 安装订阅桥 relay（systemd 常驻），让面板的订阅桥槽在没有 mihomo 的机器上可用 |
| `wb_subbridge_relay.py` | relay 本体：读 subbridge 渲染的 `config.yaml`，按 `listeners` 起 HTTP 代理端口 |
| `ops.sh` / `backup.sh` | 日常运维：状态 / 日志 / 重启 / 重建 / 健康检查 / 账号池备份（保留 14 天） |
| `smoke_test.py` | 端到端冒烟：`/health` → `/v1/models` → 真实 chat → 核对网关日志里的出口 |

## 0. 前置条件 / Prerequisites

- Docker + docker compose v2
- 宿主 Python 3（relay 与补丁脚本用；relay 只依赖标准库）
- 一个可用的出口代理节点；在面板「出口代理 → 订阅桥」里添加，桥会渲染出 `config.yaml`

## 1. 取源码 / Get the sources

```bash
git clone https://github.com/<you>/<fork>.git
cd <fork>
git archive --format=tar.gz -o /tmp/workbuddy2api-hub-src.tar.gz HEAD
scp /tmp/workbuddy2api-hub-src.tar.gz server:/tmp/
```

> 为什么用 `git archive` 而不是整仓克隆：宿主上 `git clone` 往往连不上 GitHub，而归档包只有几百 KB。

## 2. 构建与启动 / Build and start

```bash
tar -xzf /tmp/workbuddy2api-hub-src.tar.gz -C /opt/workbuddy2api-hub
cd /opt/workbuddy2api-hub
cp <fork>/deploy/deploy.sh .
bash deploy.sh
```

`deploy.sh` 做四件事：

1. 写 `Dockerfile.fork`（基底镜像走可用的镜像站，见下）；
2. `docker build -f Dockerfile.fork -t <your-image> .`；
3. 写 `docker-compose.yml` 并 `docker compose up -d`；
4. 打印 `/health` 与启动日志（API Key 就在启动日志里）。

### 基底镜像站 / Base image registry

宿主直连 `ghcr.io` / `registry-1.docker.io` 不通时，换一个可用镜像站即可：

```bash
docker build --build-arg BASE_IMAGE=ghcr.nju.edu.cn/ardeyouxipianyi/workbuddy2api-hub:latest \
  -f Dockerfile.fork -t <your-image> .
```

国内可用性实测：`ghcr.nju.edu.cn` 可用；`docker.m.daocloud.io`、`mirror.ccs.tencentyun.com`、`dockerproxy.com` 等在测试时超时或拒绝。

## 3. 出口代理：订阅桥 relay / Exit proxy: the bridge relay

上游的「订阅桥」只负责把订阅渲染成一份 mihomo `config.yaml`（每个节点一个 listener），**它不附带 mihomo 进程**；
宿主需要自己跑 mihomo 去听那些端口。拿不到 mihomo（GitHub / Docker Hub 不通）时，用本目录的 relay 顶上：

```bash
cd /opt/workbuddy2api-hub
cp <fork>/deploy/wb_subbridge_relay.py .
cp <fork>/deploy/install_relay.sh .
bash install_relay.sh
```

它会：

- 把容器里的 `/app/subbridge-data` 拷到宿主（否则重建容器就丢订阅数据）；
- 用 `patch_compose.py` 给 compose 补卷与开关，再 `docker compose up -d`；
- 写 `wb-subbridge-relay.service`（`Restart=always`）并启动；
- 打印监听端口与经 relay 的出口 IP 验证。

relay 的行为与 mihomo listener 对齐：

- `CONNECT host:port` 透传到该 listener 对应的节点，节点要密码时自动补 `Proxy-Authorization: Basic`；
- 普通绝对 URI 的 HTTP 请求同样转发；
- 支持 `http` / `https` / `socks5` / `socks5h` 四种节点类型；
- **监听端口跟着配置热重载**：轮询 `config.yaml`（默认 2 秒），新增的 listener 会被打开，
  从配置里消失的会被关闭，节点改名则原地换绑定——重渲染订阅、加节点、换端口都不需要重启进程；
- 每次新连接仍会重读配置，所以节点凭据永远是当前的。

配置项（systemd `Environment=`）：

| 变量 | 含义 |
| --- | --- |
| `WB_SUBBRIDGE_CONFIG` | 渲染出来的 `config.yaml` 路径 |
| `WB_SUBBRIDGE_HOST` | 覆盖所有 listener 的监听地址 |
| `WB_SUBBRIDGE_BIND` | 额外绑定地址（容器网络够不到 `127.0.0.1` 时绑 `172.17.0.1`） |
| `WB_SUBBRIDGE_RELOAD` | 配置轮询间隔（秒，默认 `2`，最小 `0.5`） |

> 早期版本只在启动时创建监听 socket，订阅重渲染后端口号一变（例如 `17901` → `17902~17908`）
> 就会出现「槽测试 `Connection refused`」。现在监听集合与配置保持一致，不需要手工重启。

## 4. 探测开关 / Probe switches

某些网络里 `api.ipify.org` 与 `ip-api.com` 直连不通，出口槽探测就会一直 `ok=false`。
`patch_compose.py` 会往 compose 里写这三行（**默认关，不写就保持上游行为**）：

```yaml
- "WB_EXIT_IP_ENDPOINTS=https://api.ipify.org|https://api64.ipify.org|https://ifconfig.me/ip|https://icanhazip.com|https://ident.me"
- "WB_GEO_ENDPOINTS=http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,message,country,countryCode,isp,org,as,hosting,proxy,mobile|https://ipwho.is/{ip}|https://api.ip.sb/geoip/{ip}"
- "WB_GEO_VIA_PROXY=1"
```

| 变量 | 含义 | 默认 |
| --- | --- | --- |
| `WB_EXIT_IP_ENDPOINTS` | 出口 IP 回显服务链，`\|` 或 `;` 分隔，按序尝试 | 只有 `https://api.ipify.org` |
| `WB_GEO_ENDPOINTS` | 归属地查询服务链，`{ip}` 或 `%s` 占位 | 只有 `ip-api.com` |
| `WB_GEO_VIA_PROXY` | 归属地查询是否改走被测代理 | 关 |

## 5. 启用槽并绑定账号 / Enable the slot and bind the accounts

面板里也能点；命令行等价操作：

```bash
# 1) 探测槽（确认能出网）
curl -s -X POST http://127.0.0.1:8788/proxy/slots/test \
  -H "Content-Type: application/json" -H "X-Panel-Token: $PANEL_TOKEN" \
  -d '{"id":"slot-1"}'

# 2) 启用槽（url 填 relay 在该节点上的监听地址）
#    端口由订阅桥分配，看 accounts/settings.json 里的 proxy_slots，或 subbridge-data/portmap.json
curl -s -X POST http://127.0.0.1:8788/proxy/slots/save ...

# 3) 账号绑定槽
curl -s -X POST http://127.0.0.1:8788/accounts/set \
  -H "Content-Type: application/json" -H "X-Panel-Token: $PANEL_TOKEN" \
  -d '{"uid":"<uid>","proxySlot":"slot-1"}'
```

> 坑：先探测、再保存、再探测一次。保存用的是保存前抓到的槽数据，会把刚探测到的出口字段覆盖成空。
> 面板里点「测试」再点「保存」通常是对的顺序。

## 6. 冒烟 / Smoke test

```bash
python3 <fork>/deploy/smoke_test.py            # 默认读 http://127.0.0.1:8788
WB_BASE=http://127.0.0.1:8788 python3 <fork>/deploy/smoke_test.py
```

脚本会依次做 `/health`、`/v1/models`、一次真实 `chat/completions`，再从容器日志里核对
`chat done: ... slot=slot-1 egress=...` 这行——只有它出现，才说明流量真的走了出口代理。

## 7. 运维 / Day-to-day

```bash
bash ops.sh status     # 容器状态
bash ops.sh logs 100   # 跟随日志
bash ops.sh restart    # 重启
bash ops.sh rebuild    # 重新构建镜像并强制重建容器
bash ops.sh health     # /health
bash ops.sh backup     # 账号池备份（保留 14 天）

# 每日备份（crontab）
17 3 * * * /opt/workbuddy2api-hub/backup.sh >> /var/log/wb-backup.log 2>&1
```

## 8. 常见问题 / Troubleshooting

| 症状 | 原因 / 原因 | 处理 |
| --- | --- | --- |
| 槽探测 `ok:false`、`Connection refused` | relay 没起 / 端口没绑到容器够得到的地址 / **订阅重渲染后端口号变了** | `systemctl status wb-subbridge-relay`、`ss -ltnp \| grep 179`、`cat subbridge-data/portmap.json`；确认 relay 版本支持热重载（日志出现 `serving listener ...`） |
| 换了订阅后原来的槽全部报错 | 旧槽记录的端口已经不存在 | 面板里「同步订阅」重新生成槽，再逐个「测试」 |
| 槽探测 `ok:false`、没有报错 | 回显服务直连不通 | 配 `WB_EXIT_IP_ENDPOINTS` |
| 归属地显示为空 | 归属地服务直连不通 | 配 `WB_GEO_ENDPOINTS`，或打开 `WB_GEO_VIA_PROXY=1` |
| 日志里 `egress=direct` | 账号没绑槽 / 槽没启用 / **绑的槽已被同步流程删掉** | 看 `/proxy/slots` 的 `enabled` 与 `bound`；`accounts/*.json` 里的 `proxySlot` 必须指向现存槽 |
| 容器重建后订阅没了 | `subbridge-data` 没挂卷 | 跑 `install_relay.sh`（第 2 步会补卷） |
