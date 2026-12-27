#!/bin/bash
# ==========================================
# 闲鱼自动回复系统 - 本地源码构建并部署脚本
# 从源码构建Docker镜像，无需从远程仓库拉取
# 用法: bash build.sh [rebuild|start|stop|restart|logs|status]
# ==========================================

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

WORK_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$WORK_DIR/docker-compose.yml"
ENV_FILE="$WORK_DIR/.env"

# 项目容器名前缀
PROJECT_NAME="xianyu-auto-reply"
# 本项目的容器名列表
CONTAINERS=(
    "xianyu-mysql"
    "xianyu-redis"
    "xianyu-websocket"
    "xianyu-backend-web"
    "xianyu-scheduler"
    "xianyu-frontend"
)

echo "=========================================="
echo "  闲鱼自动回复系统 - 本地源码构建"
echo "=========================================="
echo ""

# ========== 检查环境 ==========
if ! command -v docker &> /dev/null; then
    echo -e "${RED}错误: Docker 未安装${NC}"
    exit 1
fi

if docker compose version &> /dev/null; then
    DC="docker compose"
elif command -v docker-compose &> /dev/null; then
    DC="docker-compose"
else
    echo -e "${RED}错误: Docker Compose 未安装${NC}"
    exit 1
fi

export COMPOSE_PROJECT_NAME="$PROJECT_NAME"

echo "[信息] Docker: $(docker --version)"
echo "[信息] Compose: $DC"
echo "[信息] 项目目录: $WORK_DIR"
echo ""

source "$WORK_DIR/scripts/source_compose.sh"

# ========== 生成 .env（首次） ==========
generate_env() {
    if [ -f "$ENV_FILE" ]; then
        # 只补齐缺失项，保留已有网段、代理地址和用户信任配置。
        if ! grep -qE '^[[:space:]]*(export[[:space:]]+)?DB_TYPE[[:space:]]*=' "$ENV_FILE"; then
            printf '\nDB_TYPE=%s\n' "${DB_TYPE:-mysql}" >> "$ENV_FILE"
        fi
        if [ "${REDIS_ENABLED+x}" = x ] && ! grep -qE '^[[:space:]]*(export[[:space:]]+)?REDIS_ENABLED[[:space:]]*=' "$ENV_FILE"; then
            printf 'REDIS_ENABLED=%s\n' "$REDIS_ENABLED" >> "$ENV_FILE"
        fi
        for proxy_setting in 'FRONTEND_BIND_ADDRESS=0.0.0.0' 'XIANYU_NETWORK_SUBNET=172.30.56.0/24' 'FRONTEND_IPV4_ADDRESS=172.30.56.10' 'TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128,${FRONTEND_IPV4_ADDRESS}/32'; do
            proxy_key=${proxy_setting%%=*}
            if ! grep -qE "^[[:space:]]*(export[[:space:]]+)?${proxy_key}[[:space:]]*=" "$ENV_FILE"; then
                printf '\n%s\n' "$proxy_setting" >> "$ENV_FILE"
            fi
        done
        return
    fi
    echo -e "${YELLOW}[提示] 首次构建，生成默认 .env 配置${NC}"
    local_redis_setting=${REDIS_ENABLED-}
    resolve_storage_settings
    printf '# 数据库类型：默认 mysql；可选 sqlite\nDB_TYPE=%s\n' "$DB_TYPE" > "$ENV_FILE"
    printf '# Redis 留空随数据库类型；显式设置 true 或 false。\nREDIS_ENABLED=%s\n\n' "${local_redis_setting:+$REDIS_ENABLED}" >> "$ENV_FILE"
    cat >> "$ENV_FILE" << 'ENVEOF'
# ==========================================
# 闲鱼自动回复系统 - 环境变量配置（本地构建）
# ==========================================

# MySQL数据库
MYSQL_ROOT_PASSWORD=xianyu@2026
MYSQL_DATABASE=xianyu_data
MYSQL_USER=xianyu
MYSQL_PASSWORD=xianyu@2026
MYSQL_MAX_CONNECTIONS=4000

# 数据库连接池（三个服务峰值合计 2640，低于 MySQL 最大连接数并预留管理连接）
BACKEND_DB_POOL_SIZE=800
BACKEND_DB_MAX_OVERFLOW=60
WEBSOCKET_DB_POOL_SIZE=800
WEBSOCKET_DB_MAX_OVERFLOW=150
SCHEDULER_DB_POOL_SIZE=800
SCHEDULER_DB_MAX_OVERFLOW=30
DB_POOL_TIMEOUT=30
DB_POOL_RECYCLE=1800
DB_POOL_PRE_PING=true
DB_POOL_USE_LIFO=true
DB_CONNECT_TIMEOUT=10

# Redis
REDIS_USERNAME=
REDIS_PASSWORD=xianyu@2026
REDIS_DB=0
REDIS_POOL_SIZE=800
REDIS_SOCKET_TIMEOUT=5
REDIS_SOCKET_CONNECT_TIMEOUT=3
REDIS_SOCKET_KEEPALIVE=true
REDIS_SOCKET_KEEPALIVE_IDLE=60
REDIS_SOCKET_KEEPALIVE_INTERVAL=10
REDIS_SOCKET_KEEPALIVE_COUNT=3
REDIS_HEALTH_CHECK_INTERVAL=30
REDIS_PROTOCOL=2
REDIS_STARTUP_MAX_RETRIES=5
REDIS_STARTUP_RETRY_BASE_DELAY=1
REDIS_STARTUP_RETRY_CAP_DELAY=10

# 说明：JWT 密钥由数据库统一托管（首次启动自动生成并持久化），无需在此配置

# 端口
# 公网直连使用 0.0.0.0；仅走宿主机反代时改为 127.0.0.1。
FRONTEND_BIND_ADDRESS=0.0.0.0
FRONTEND_PORT=9000
XIANYU_NETWORK_SUBNET=172.30.56.0/24
FRONTEND_IPV4_ADDRESS=172.30.56.10
TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128,${FRONTEND_IPV4_ADDRESS}/32
BACKEND_WEB_PORT=8089
WEBSOCKET_PORT=8090
SCHEDULER_PORT=8091

# 日志级别
LOG_LEVEL=INFO
LOG_FILE_MAX_SIZE=70 MB

# 在线安装：SSH 连接超时、脚本执行上限和任务日志保留期（秒）
ONLINE_INSTALL_CONNECT_TIMEOUT=60
ONLINE_INSTALL_TIMEOUT=7200
ONLINE_INSTALL_RETENTION_SECONDS=86400
CARD_REQUEST_MAX_BYTES=52428800

# Token过期时间（分钟）
ACCESS_TOKEN_EXPIRE_MINUTES=1440
REFRESH_TOKEN_EXPIRE_MINUTES=10080

# 定时任务间隔（秒）
REDELIVERY_INTERVAL=5
RATE_INTERVAL=20

# 验证码并发数
MAX_CAPTCHA_CONCURRENT=3

# 极验滑动验证码可选配置见 backend-web/.env.example，未填写沿用默认值。
ENVEOF
    echo -e "${GREEN}✓ 已生成 .env 文件，如需修改请编辑后重新运行${NC}"
    echo ""
}

# ========== 停止并清理旧容器和镜像 ==========
clean_old() {
    echo -e "${YELLOW}[步骤 1/3] 停止并删除本项目旧容器...${NC}"
    "${DC_CMD[@]}" down --remove-orphans 2>/dev/null || true

    # 删除可能残留的容器
    for c in "${CONTAINERS[@]}"; do
        if docker ps -a --format '{{.Names}}' | grep -q "^${c}$"; then
            echo "  删除残留容器: $c"
            docker rm -f "$c" 2>/dev/null || true
        fi
    done
    echo -e "${GREEN}✓ 旧容器已清理${NC}"
    echo ""

    echo -e "${YELLOW}[步骤 2/3] 删除本项目旧镜像...${NC}"
    # 只删除本compose文件构建的镜像，不影响其他项目
    "${DC_CMD[@]}" down --rmi local 2>/dev/null || true
    echo -e "${GREEN}✓ 旧镜像已清理${NC}"
    echo ""
}

# ========== 从源码构建镜像 ==========
build_images() {
    echo -e "${YELLOW}[步骤 3/3] 从源码构建镜像（可能需要较长时间）...${NC}"
    echo ""

    echo -e "${CYAN}>>> 构建 Backend-Web 镜像...${NC}"
    "${DC_CMD[@]}" build backend-web
    echo -e "${GREEN}✓ Backend-Web 镜像构建完成${NC}"
    echo ""

    echo -e "${CYAN}>>> 构建 WebSocket 镜像（含Playwright）...${NC}"
    "${DC_CMD[@]}" build websocket
    echo -e "${GREEN}✓ WebSocket 镜像构建完成${NC}"
    echo ""

    echo -e "${CYAN}>>> 构建 Scheduler 镜像...${NC}"
    "${DC_CMD[@]}" build scheduler
    echo -e "${GREEN}✓ Scheduler 镜像构建完成${NC}"
    echo ""

    echo -e "${CYAN}>>> 构建 Frontend 镜像（Node编译+Nginx）...${NC}"
    "${DC_CMD[@]}" build frontend
    echo -e "${GREEN}✓ Frontend 镜像构建完成${NC}"
    echo ""

    echo -e "${GREEN}✓ 全部镜像构建完成！${NC}"
}

# ========== 启动服务 ==========
start_services() {
    echo -e "${YELLOW}启动所有服务...${NC}"
    "${DC_CMD[@]}" up -d --remove-orphans
    stop_disabled_storage
    echo ""
    echo "[信息] 等待服务启动..."
    sleep 15
    "${DC_CMD[@]}" ps
    echo ""
    echo -e "${GREEN}=========================================="
    echo "  部署完成！"
    echo "==========================================${NC}"
    echo ""
    echo "服务访问地址："
    frontend_port=$(grep -E '^FRONTEND_PORT=' "$ENV_FILE" | cut -d '=' -f2 | tr -d '\r')
    echo "  宿主机反代目标: http://127.0.0.1:${frontend_port:-9000}"
    echo "  后端 / WebSocket / Scheduler: 仅项目容器网络访问"
    echo "  公网直连（需对外绑定并放行端口）: http://服务器公网IP:${frontend_port:-9000}"
    echo ""
    echo "默认账号: admin / admin123"
    echo ""
    echo "常用命令："
    echo "  查看日志: bash $0 logs"
    echo "  停止服务: bash $0 stop"
    echo "  重启服务: bash $0 restart"
    echo "  重新构建: bash $0 rebuild"
    echo "  服务状态: bash $0 status"
    echo ""
}

# ========== 命令分发 ==========
CMD="${1:-rebuild}"

case "$CMD" in
    rebuild)
        generate_env
        configure_compose
        clean_old
        build_images
        start_services
        ;;
    start)
        generate_env
        configure_compose
        echo -e "${YELLOW}启动服务...${NC}"
        "${DC_CMD[@]}" up -d --remove-orphans
        stop_disabled_storage
        sleep 10
        "${DC_CMD[@]}" ps
        ;;
    stop)
        configure_compose
        echo -e "${YELLOW}停止服务...${NC}"
        stop_disabled_storage
        "${DC_CMD[@]}" down --remove-orphans
        echo -e "${GREEN}✓ 服务已停止${NC}"
        ;;
    restart)
        configure_compose
        echo -e "${YELLOW}重启服务...${NC}"
        # 强制重建以同时实现真正的重启和配置切换，既有挂载卷保留。
        "${DC_CMD[@]}" up -d --force-recreate --remove-orphans
        # 停掉本次模式不再使用的基础设施；不删除服务或持久化卷。
        stop_disabled_storage
        sleep 10
        "${DC_CMD[@]}" ps
        ;;
    logs)
        configure_compose
        "${DC_CMD[@]}" logs -f --tail=100
        ;;
    status)
        configure_compose
        "${DC_CMD[@]}" ps
        ;;
    *)
        echo "用法: bash $0 [rebuild|start|stop|restart|logs|status]"
        echo ""
        echo "  rebuild  - 删除旧容器和镜像，重新从源码构建并启动（默认）"
        echo "  start    - 启动服务（不重新构建）"
        echo "  stop     - 停止所有服务"
        echo "  restart  - 重启所有服务"
        echo "  logs     - 查看实时日志"
        echo "  status   - 查看服务状态"
        exit 1
        ;;
esac
