#!/bin/bash
# 号池识图相关补丁重放脚本
#
# 背景：wb_proxy.py / wb_tiers.py 的修改是 docker cp 进容器的，编辑在宿主机的
# /opt/workbuddy2api-hub/ 下。容器 `docker compose up -d --force-recreate` 重建后
# 容器内代码会回到镜像里的旧版本，需要重新注入。
#
# 用法：
#   bash /opt/workbuddy2api-hub/apply-patches.sh          # 注入并重启
#   bash /opt/workbuddy2api-hub/apply-patches.sh --check  # 只检查，不改动
set -e
HUB=/opt/workbuddy2api-hub
CONTAINER=wb-proxy
CHECK=0
[ "$1" = "--check" ] && CHECK=1

echo '=== 检查宿主机源码里的补丁 ==='
fail=0

# 补丁 1：glm-5v-turbo 显式 effort 白名单
if grep -q 'EXPLICIT_EFFORT_MODELS = frozenset({"glm-5.1", "glm-5v-turbo"})' $HUB/wb_proxy.py; then
    echo '  [OK]   wb_proxy.py: glm-5v-turbo 在 EXPLICIT_EFFORT_MODELS'
else
    echo '  [MISS] wb_proxy.py: 缺少 glm-5v-turbo effort 白名单'
    fail=1
fi

# 补丁 2：hy3 付费门控兜底
if grep -q 'BUNDLED_PRO_MODELS' $HUB/wb_tiers.py; then
    echo '  [OK]   wb_tiers.py: BUNDLED_PRO_MODELS 已注入'
else
    echo '  [MISS] wb_tiers.py: 缺少 BUNDLED_PRO_MODELS'
    fail=1
fi

echo
echo '=== 检查容器内 ==='
for f in wb_proxy.py wb_tiers.py; do
    if docker exec $CONTAINER test -f /app/$f 2>/dev/null; then
        host_sum=$(md5sum $HUB/$f | cut -d' ' -f1)
        cont_sum=$(docker exec $CONTAINER md5sum /app/$f 2>/dev/null | cut -d' ' -f1)
        if [ "$host_sum" = "$cont_sum" ]; then
            echo "  [OK]   $f 容器内与宿主机一致"
        else
            echo "  [DIFF] $f 容器内与宿主机不一致 (host=${host_sum:0:8} cont=${cont_sum:0:8})"
            fail=1
        fi
    else
        echo "  [MISS] $f 容器内不存在"
        fail=1
    fi
done

echo
if [ $CHECK -eq 1 ]; then
    [ $fail -eq 0 ] && echo '全部一致，无需操作' || echo '存在差异；去掉 --check 运行以注入'
    exit $fail
fi

if [ $fail -eq 0 ]; then
    echo '已全部一致，跳过注入'
    exit 0
fi

echo '=== 注入补丁并重启 ==='
docker cp $HUB/wb_proxy.py $CONTAINER:/app/wb_proxy.py
docker cp $HUB/wb_tiers.py $CONTAINER:/app/wb_tiers.py
docker restart $CONTAINER
sleep 6
docker ps --filter name=$CONTAINER --format '  {{.Names}} {{.Status}}'

echo
echo '=== 验证 ==='
docker exec $CONTAINER python3 -c "
import sys; sys.path.insert(0,'/app')
import wb_tiers
print('  hy3 requires_pro =', wb_tiers.requires_pro('hy3','cn'))
"
