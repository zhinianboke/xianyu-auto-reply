#!/bin/bash
# ==========================================
# 闲鱼自动回复系统 - 远程 MySQL/Redis 一键部署脚本
# 数据库可选远程 MySQL 或本机 SQLite；Redis 在 SQLite 模式下可关闭
# 自动生成 docker-compose.remote.yml 与 .env.remote 并拉取镜像启动
# 用法: bash deploy_remote.sh
# ==========================================

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

WORK_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$WORK_DIR/docker-compose.remote.yml"
ENV_FILE="$WORK_DIR/.env.remote"

echo "=========================================="
echo "  闲鱼自动回复系统 - 远程 MySQL/Redis 部署"
echo "=========================================="
echo ""

# ========== 检查环境 ==========
if ! command -v docker &> /dev/null; then
    echo -e "${RED}错误: Docker 未安装，请先安装 Docker${NC}"
    echo "安装教程: https://docs.docker.com/get-docker/"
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

export COMPOSE_PROJECT_NAME=xianyu-auto-reply
read -r -a DC_CMD <<< "$DC"
DC_CMD+=(-f "$COMPOSE_FILE" --env-file "$ENV_FILE")
printf -v printable_compose '%q ' "${DC_CMD[@]}"

echo -e "${CYAN}[信息] Docker: $(docker --version)${NC}"
echo -e "${CYAN}[信息] Compose: $DC${NC}"
echo -e "${CYAN}[信息] 项目目录: $WORK_DIR${NC}"
echo ""

# Shell 环境变量优先；只读取指定配置，不执行 .env。
read_env_setting() {
    [ -f "$ENV_FILE" ] || return 0
    sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*(.*)$/\2/p" "$ENV_FILE" |
        tail -n 1 |
        sed -E "s/[[:space:]]+#.*$//; s/[[:space:]]+$//; s/^['\"](.*)['\"]$/\1/"
}

resolve_storage_settings() {
    local redis_setting
    DB_TYPE=${DB_TYPE-$(read_env_setting DB_TYPE)}
    DB_TYPE=$(printf '%s' "$DB_TYPE" | tr '[:upper:]' '[:lower:]' | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//')
    DB_TYPE=${DB_TYPE:-mysql}
    case "$DB_TYPE" in
        mysql|sqlite) ;;
        *)
            printf '[错误] DB_TYPE 只支持 mysql 或 sqlite，当前值：%s\n' "$DB_TYPE" >&2
            exit 1
            ;;
    esac

    redis_setting=${REDIS_ENABLED-$(read_env_setting REDIS_ENABLED)}
    redis_setting=$(printf '%s' "$redis_setting" | tr '[:upper:]' '[:lower:]' | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//')
    case "$redis_setting" in
        '') if [ "$DB_TYPE" = mysql ]; then REDIS_ENABLED=true; else REDIS_ENABLED=false; fi ;;
        true|t|yes|y|on|1) REDIS_ENABLED=true ;;
        false|f|no|n|off|0) REDIS_ENABLED=false ;;
        *)
            printf '[错误] REDIS_ENABLED 只支持布尔值，留空时随数据库类型。\n' >&2
            exit 1
            ;;
    esac
    if [ "$DB_TYPE" = mysql ] && [ "$REDIS_ENABLED" = false ]; then
        printf '[错误] MySQL 模式要求启用 Redis。\n' >&2
        exit 1
    fi
    export DB_TYPE REDIS_ENABLED
}

# ========== 生成 .env.remote 配置文件 ==========
if [ ! -f "$ENV_FILE" ]; then
    echo -e "${YELLOW}[提示] 首次部署，生成默认配置文件 .env.remote${NC}"
    local_redis_setting=${REDIS_ENABLED-}
    resolve_storage_settings
    printf '# 数据库类型：默认 mysql；可选 sqlite\nDB_TYPE=%s\n' "$DB_TYPE" > "$ENV_FILE"
    printf '# Redis 留空随数据库类型；显式设置 true 或 false。\nREDIS_ENABLED=%s\n\n' "${local_redis_setting:+$REDIS_ENABLED}" >> "$ENV_FILE"
    cat >> "$ENV_FILE" << 'ENVEOF'
# ==========================================
# 闲鱼自动回复系统 - 远程 MySQL / Redis 环境变量配置
# ==========================================

# ========== 远程 MySQL 配置（DB_TYPE=mysql 时必填） ==========
# 注意：不要填 localhost / 127.0.0.1（容器内会指向容器自身）
# 远程库需提前创建好 MYSQL_DATABASE，并授权 MYSQL_USER 可从部署机 IP 远程访问
# 建议远程 MySQL 持久设置 max_connect_errors=100000；出现 1129 时需由管理员执行 FLUSH HOSTS
MYSQL_HOST=your-remote-mysql-host
MYSQL_PORT=3306
MYSQL_DATABASE=xianyu_data
MYSQL_USER=xianyu
MYSQL_PASSWORD=xianyu@2026

# 数据库连接池配置（三个服务峰值合计 2640）
# 远程 MySQL 的 max_connections 必须大于该合计值并预留管理连接，建议不低于 4000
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

# ========== 远程 Redis 配置（必填，请改成你的远程 Redis 地址） ==========
# 同样不要填 localhost / 127.0.0.1
REDIS_HOST=your-remote-redis-host
REDIS_PORT=6379
REDIS_USERNAME=
# 有密码时填写实际密码；无密码时填写 REDIS_PASSWORD=（保留空值）
# 删除 REDIS_PASSWORD 整个配置项才会使用默认密码 xianyu@2026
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

# 端口配置
# 公网直连使用 0.0.0.0；仅走宿主机反代时改为 127.0.0.1。
FRONTEND_BIND_ADDRESS=0.0.0.0
FRONTEND_PORT=9000
XIANYU_NETWORK_SUBNET=172.30.56.0/24
FRONTEND_IPV4_ADDRESS=172.30.56.10
TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128,${FRONTEND_IPV4_ADDRESS}/32
BACKEND_WEB_PORT=8089
WEBSOCKET_PORT=8090
SCHEDULER_PORT=8091

# 镜像配置
IMAGE_REGISTRY=registry.cn-shanghai.aliyuncs.com/zhinian-software
IMAGE_TAG=latest

# 日志级别及在线安装时限（秒）
LOG_LEVEL=INFO
LOG_FILE_MAX_SIZE=70 MB
ONLINE_INSTALL_CONNECT_TIMEOUT=60
ONLINE_INSTALL_TIMEOUT=7200
ONLINE_INSTALL_RETENTION_SECONDS=86400
CARD_REQUEST_MAX_BYTES=52428800
# SQL 日志开关：true=打印每条执行的完整 SQL（便于排查）；默认 false，高并发生产环境建议保持关闭
SQL_ECHO=false
# IM Token 缓存基础 TTL 随机区间（小时）；之后追加 1~5 小时秒级随机偏移
TOKEN_CACHE_TTL_MIN_HOURS=5
TOKEN_CACHE_TTL_MAX_HOURS=10
# Token过期时间（分钟）
ACCESS_TOKEN_EXPIRE_MINUTES=1440
REFRESH_TOKEN_EXPIRE_MINUTES=10080

# 极验配置可选，变量说明见 backend-web/.env.example。

# 定时任务间隔（分钟）
REDELIVERY_INTERVAL=5
RATE_INTERVAL=20

# 验证码并发数
MAX_CAPTCHA_CONCURRENT=3

# WebSocket 启动时是否自动连接账号
AUTO_START_WEBSOCKET=true
# 滑块验证 DrissionPage 兜底引擎（主引擎失败后重试）：开关 / 超时秒 / 无头
CAPTCHA_DRISSIONPAGE_FALLBACK_ENABLED=false
CAPTCHA_DRISSIONPAGE_TIMEOUT=25
CAPTCHA_DRISSIONPAGE_HEADLESS=true

# 分销卡券上游服务基址（「分销卡券」页面提货 + 个人设置一键创建对接卡密秘钥共用此基址）
CARD_DOCK_BASE_URL=http://backend.zhinianboke.com
# 个人设置「对接卡密秘钥」一键创建密钥的鉴权 key（基址复用 CARD_DOCK_BASE_URL）
EXTERNAL_API_KEY=zhinian_bk

# 前端公网访问地址（用于生成前端页面分享链接，留空则使用默认）
FRONTEND_PUBLIC_URL=
# 启动时是否自动启动 Goofish 定时采集任务
AUTO_START_CRAWL_JOBS=true
# 远程官方服务基址（仪表盘广告、系统公告 = 本地内容 + 远程官方内容）
REMOTE_OFFICIAL_BASE_URL=https://xy.zhinianboke.com
# 是否启用远程官方广告合并展示（官方服务器自身部署建议设为 false）
ENABLE_REMOTE_ADS=true
# 是否启用远程官方公告合并展示（官方服务器自身部署建议设为 false）
ENABLE_REMOTE_ANNOUNCEMENTS=true
# 是否启用远程官方弹窗公告合并展示（官方服务器自身部署建议设为 false）
ENABLE_REMOTE_POPUP_ANNOUNCEMENTS=true
ENVEOF
    echo -e "${GREEN}✓ 已生成 .env.remote 文件${NC}"
    echo -e "${RED}[重要] 请先编辑 $ENV_FILE 选择数据库类型并按所选模式填写连接信息，${NC}"
    echo -e "${RED}       填写完成后重新运行 bash deploy_remote.sh${NC}"
    exit 0
fi

# 仅补齐缺失配置，保留已有值；可信地址引用实际前端 IP，不扩大为整个容器网段。
if ! grep -qE '^[[:space:]]*(export[[:space:]]+)?DB_TYPE[[:space:]]*=' "$ENV_FILE"; then
    printf '\nDB_TYPE=%s\n' "${DB_TYPE:-mysql}" >> "$ENV_FILE"
fi
if [ "${REDIS_ENABLED+x}" = x ] && ! grep -qE '^[[:space:]]*(export[[:space:]]+)?REDIS_ENABLED[[:space:]]*=' "$ENV_FILE"; then
    printf 'REDIS_ENABLED=%s\n' "$REDIS_ENABLED" >> "$ENV_FILE"
fi
for proxy_setting in 'FRONTEND_BIND_ADDRESS=0.0.0.0' 'XIANYU_NETWORK_SUBNET=172.30.56.0/24' 'FRONTEND_IPV4_ADDRESS=172.30.56.10'; do
    proxy_key=${proxy_setting%%=*}
    if ! grep -qE "^[[:space:]]*(export[[:space:]]+)?${proxy_key}[[:space:]]*=" "$ENV_FILE"; then
        printf '\n%s\n' "$proxy_setting" >> "$ENV_FILE"
    fi
done

# Resolve the default trusted proxy against the effective frontend address before
# Compose interpolates the generated file. Compose does not recursively expand
# variable references contained inside another variable's default expression.
frontend_ipv4_address=${FRONTEND_IPV4_ADDRESS-$(read_env_setting FRONTEND_IPV4_ADDRESS)}
frontend_ipv4_address=${frontend_ipv4_address:-172.30.56.10}
if [ "${TRUSTED_PROXY_CIDRS+x}" = x ]; then
    trusted_proxy_cidrs=$TRUSTED_PROXY_CIDRS
elif grep -qE '^[[:space:]]*(export[[:space:]]+)?TRUSTED_PROXY_CIDRS[[:space:]]*=' "$ENV_FILE"; then
    trusted_proxy_cidrs=$(read_env_setting TRUSTED_PROXY_CIDRS)
else
    trusted_proxy_cidrs="127.0.0.1/32,::1/128,${frontend_ipv4_address}/32"
fi
trusted_proxy_cidrs=${trusted_proxy_cidrs//\$\{FRONTEND_IPV4_ADDRESS\}/$frontend_ipv4_address}
export TRUSTED_PROXY_CIDRS=$trusted_proxy_cidrs

# ========== 生成 docker-compose.remote.yml（远程镜像 + 远程 MySQL/Redis） ==========
echo "[信息] 生成 docker-compose.remote.yml..."
resolve_storage_settings
# 固定两项模式值，后续 Compose 运维命令与本次拓扑一致。
sed -e "s/^      - DB_TYPE=.*/      - DB_TYPE=$DB_TYPE/" \
    -e "s/^      - REDIS_ENABLED=.*/      - REDIS_ENABLED=$REDIS_ENABLED/" > "$COMPOSE_FILE" << 'COMPOSEEOF'
# Docker Compose 配置文件 - 远程 MySQL / Redis 版
# 闲鱼自动回复系统 - 使用外部（远程）MySQL 和 Redis，仅启动应用服务
# 由 deploy_remote.sh 自动生成，请勿手动修改

services:
  # ====== 应用服务（远程镜像 + 远程 MySQL/Redis） ======

  # Backend-Web 服务
  backend-web:
    image: ${IMAGE_REGISTRY:-registry.cn-shanghai.aliyuncs.com/zhinian-software}/xianyu-backend-web:${IMAGE_TAG:-latest}
    container_name: xianyu-backend-web
    restart: unless-stopped
    environment:
      - ENVIRONMENT=production
      - DB_TYPE=mysql
      - REDIS_ENABLED=true
      - SQLITE_PATH=/app/data/xianyu.db
      - MYSQL_HOST=${MYSQL_HOST:-}
      - MYSQL_PORT=${MYSQL_PORT:-3306}
      - MYSQL_USER=${MYSQL_USER:-xianyu}
      - MYSQL_PASSWORD=${MYSQL_PASSWORD:-xianyu@2026}
      - MYSQL_DATABASE=${MYSQL_DATABASE:-xianyu_data}
      - DB_POOL_SIZE=${BACKEND_DB_POOL_SIZE:-800}
      - DB_MAX_OVERFLOW=${BACKEND_DB_MAX_OVERFLOW:-60}
      - DB_POOL_TIMEOUT=${DB_POOL_TIMEOUT:-30}
      - DB_POOL_RECYCLE=${DB_POOL_RECYCLE:-1800}
      - DB_POOL_PRE_PING=${DB_POOL_PRE_PING:-true}
      - DB_POOL_USE_LIFO=${DB_POOL_USE_LIFO:-true}
      - DB_CONNECT_TIMEOUT=${DB_CONNECT_TIMEOUT:-10}
      - REDIS_HOST=${REDIS_HOST:-}
      - REDIS_PORT=${REDIS_PORT:-6379}
      - REDIS_USERNAME=${REDIS_USERNAME:-}
      - REDIS_PASSWORD=${REDIS_PASSWORD-xianyu@2026}
      - REDIS_DB=${REDIS_DB:-0}
      - REDIS_POOL_SIZE=${REDIS_POOL_SIZE:-800}
      - REDIS_SOCKET_TIMEOUT=${REDIS_SOCKET_TIMEOUT:-5}
      - REDIS_SOCKET_CONNECT_TIMEOUT=${REDIS_SOCKET_CONNECT_TIMEOUT:-3}
      - REDIS_SOCKET_KEEPALIVE=${REDIS_SOCKET_KEEPALIVE:-true}
      - REDIS_SOCKET_KEEPALIVE_IDLE=${REDIS_SOCKET_KEEPALIVE_IDLE:-60}
      - REDIS_SOCKET_KEEPALIVE_INTERVAL=${REDIS_SOCKET_KEEPALIVE_INTERVAL:-10}
      - REDIS_SOCKET_KEEPALIVE_COUNT=${REDIS_SOCKET_KEEPALIVE_COUNT:-3}
      - REDIS_HEALTH_CHECK_INTERVAL=${REDIS_HEALTH_CHECK_INTERVAL:-30}
      - REDIS_PROTOCOL=${REDIS_PROTOCOL:-2}
      - REDIS_STARTUP_MAX_RETRIES=${REDIS_STARTUP_MAX_RETRIES:-5}
      - REDIS_STARTUP_RETRY_BASE_DELAY=${REDIS_STARTUP_RETRY_BASE_DELAY:-1}
      - REDIS_STARTUP_RETRY_CAP_DELAY=${REDIS_STARTUP_RETRY_CAP_DELAY:-10}
      - BACKEND_WEB_PORT=8089
      - CARD_REQUEST_MAX_BYTES=${CARD_REQUEST_MAX_BYTES:-52428800}
      - ONLINE_INSTALL_CONNECT_TIMEOUT=${ONLINE_INSTALL_CONNECT_TIMEOUT:-60}
      - ONLINE_INSTALL_TIMEOUT=${ONLINE_INSTALL_TIMEOUT:-7200}
      - ONLINE_INSTALL_RETENTION_SECONDS=${ONLINE_INSTALL_RETENTION_SECONDS:-86400}
      - HOST=0.0.0.0
      - TRUSTED_PROXY_CIDRS=${TRUSTED_PROXY_CIDRS}
      - JWT_ALGORITHM=HS256
      - ACCESS_TOKEN_EXPIRE_MINUTES=${ACCESS_TOKEN_EXPIRE_MINUTES:-1440}
      - REFRESH_TOKEN_EXPIRE_MINUTES=${REFRESH_TOKEN_EXPIRE_MINUTES:-10080}
      - INTERNAL_API_TOKEN=${INTERNAL_API_TOKEN:-}
      - CORS_ORIGINS=*
      - GEETEST_CAPTCHA_ID
      - GEETEST_PRIVATE_KEY
      - GEETEST_USER_ID
      - GEETEST_CLIENT_TYPE
      - GEETEST_API_URL
      - GEETEST_REGISTER_URL
      - GEETEST_VALIDATE_URL
      - GEETEST_VERSION
      - GEETEST_TIMEOUT
      - GEETEST_STATUS_TTL_SECONDS
      - GEETEST_SDK_URL
      - WEBSOCKET_SERVICE_URL=http://websocket:8090
      - SCHEDULER_SERVICE_URL=http://scheduler:8091
      - FRONTEND_SERVICE_URL=${FRONTEND_SERVICE_URL:-http://frontend:80}
      - STATIC_DIR=/app/static
      - BACKUP_DIR=/app/backups
      - BACKEND_WEB_PUBLIC_URL=${BACKEND_WEB_PUBLIC_URL:-}
      - CARD_DOCK_BASE_URL=${CARD_DOCK_BASE_URL:-http://backend.zhinianboke.com}
      - EXTERNAL_API_KEY=${EXTERNAL_API_KEY:-zhinian_bk}
      - FRONTEND_PUBLIC_URL=${FRONTEND_PUBLIC_URL:-}
      - AUTO_START_CRAWL_JOBS=${AUTO_START_CRAWL_JOBS:-true}
      - REMOTE_OFFICIAL_BASE_URL=${REMOTE_OFFICIAL_BASE_URL:-https://xy.zhinianboke.com}
      - ENABLE_REMOTE_ADS=${ENABLE_REMOTE_ADS:-true}
      - ENABLE_REMOTE_ANNOUNCEMENTS=${ENABLE_REMOTE_ANNOUNCEMENTS:-true}
      - ENABLE_REMOTE_POPUP_ANNOUNCEMENTS=${ENABLE_REMOTE_POPUP_ANNOUNCEMENTS:-true}
      - BROWSER_HEADLESS=true
      - LOG_LEVEL=${LOG_LEVEL:-INFO}
      - LOG_FILE_MAX_SIZE=${LOG_FILE_MAX_SIZE:-70 MB}
      - SQL_ECHO=${SQL_ECHO:-false}
      - TOKEN_CACHE_TTL_MIN_HOURS=${TOKEN_CACHE_TTL_MIN_HOURS:-5}
      - TOKEN_CACHE_TTL_MAX_HOURS=${TOKEN_CACHE_TTL_MAX_HOURS:-10}
      - TZ=Asia/Shanghai
    volumes:
      - ./xianyu_auto_reply/logs/backend_web:/app/backend-web/logs
      - ./xianyu_auto_reply/sqlite:/app/data
      - ./xianyu_auto_reply/static:/app/static
      - ./xianyu_auto_reply/backups:/app/backups
    networks:
      - xianyu-network
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8089/health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 60s

  # WebSocket 服务
  websocket:
    image: ${IMAGE_REGISTRY:-registry.cn-shanghai.aliyuncs.com/zhinian-software}/xianyu-websocket:${IMAGE_TAG:-latest}
    container_name: xianyu-websocket
    restart: unless-stopped
    environment:
      - ENVIRONMENT=production
      - DB_TYPE=mysql
      - REDIS_ENABLED=true
      - SQLITE_PATH=/app/data/xianyu.db
      - MYSQL_HOST=${MYSQL_HOST:-}
      - MYSQL_PORT=${MYSQL_PORT:-3306}
      - MYSQL_USER=${MYSQL_USER:-xianyu}
      - MYSQL_PASSWORD=${MYSQL_PASSWORD:-xianyu@2026}
      - MYSQL_DATABASE=${MYSQL_DATABASE:-xianyu_data}
      - DB_POOL_SIZE=${WEBSOCKET_DB_POOL_SIZE:-800}
      - DB_MAX_OVERFLOW=${WEBSOCKET_DB_MAX_OVERFLOW:-150}
      - DB_POOL_TIMEOUT=${DB_POOL_TIMEOUT:-30}
      - DB_POOL_RECYCLE=${DB_POOL_RECYCLE:-1800}
      - DB_POOL_PRE_PING=${DB_POOL_PRE_PING:-true}
      - DB_POOL_USE_LIFO=${DB_POOL_USE_LIFO:-true}
      - DB_CONNECT_TIMEOUT=${DB_CONNECT_TIMEOUT:-10}
      - REDIS_HOST=${REDIS_HOST:-}
      - REDIS_PORT=${REDIS_PORT:-6379}
      - REDIS_USERNAME=${REDIS_USERNAME:-}
      - REDIS_PASSWORD=${REDIS_PASSWORD-xianyu@2026}
      - REDIS_DB=${REDIS_DB:-0}
      - REDIS_POOL_SIZE=${REDIS_POOL_SIZE:-800}
      - REDIS_SOCKET_TIMEOUT=${REDIS_SOCKET_TIMEOUT:-5}
      - REDIS_SOCKET_CONNECT_TIMEOUT=${REDIS_SOCKET_CONNECT_TIMEOUT:-3}
      - REDIS_SOCKET_KEEPALIVE=${REDIS_SOCKET_KEEPALIVE:-true}
      - REDIS_SOCKET_KEEPALIVE_IDLE=${REDIS_SOCKET_KEEPALIVE_IDLE:-60}
      - REDIS_SOCKET_KEEPALIVE_INTERVAL=${REDIS_SOCKET_KEEPALIVE_INTERVAL:-10}
      - REDIS_SOCKET_KEEPALIVE_COUNT=${REDIS_SOCKET_KEEPALIVE_COUNT:-3}
      - REDIS_HEALTH_CHECK_INTERVAL=${REDIS_HEALTH_CHECK_INTERVAL:-30}
      - REDIS_PROTOCOL=${REDIS_PROTOCOL:-2}
      - REDIS_STARTUP_MAX_RETRIES=${REDIS_STARTUP_MAX_RETRIES:-5}
      - REDIS_STARTUP_RETRY_BASE_DELAY=${REDIS_STARTUP_RETRY_BASE_DELAY:-1}
      - REDIS_STARTUP_RETRY_CAP_DELAY=${REDIS_STARTUP_RETRY_CAP_DELAY:-10}
      - WEBSOCKET_PORT=8090
      - HOST=0.0.0.0
      - MAX_CAPTCHA_CONCURRENT=${MAX_CAPTCHA_CONCURRENT:-3}
      - BROWSER_HEADLESS=true
      - AUTO_START_WEBSOCKET=${AUTO_START_WEBSOCKET:-true}
      - CAPTCHA_DRISSIONPAGE_FALLBACK_ENABLED=${CAPTCHA_DRISSIONPAGE_FALLBACK_ENABLED:-false}
      - CAPTCHA_DRISSIONPAGE_TIMEOUT=${CAPTCHA_DRISSIONPAGE_TIMEOUT:-25}
      - CAPTCHA_DRISSIONPAGE_HEADLESS=${CAPTCHA_DRISSIONPAGE_HEADLESS:-true}
      - BACKEND_WEB_SERVICE_URL=http://backend-web:8089
      - INTERNAL_API_TOKEN=${INTERNAL_API_TOKEN:-}
      - STATIC_DIR=/app/static
      - LOG_LEVEL=${LOG_LEVEL:-INFO}
      - LOG_FILE_MAX_SIZE=${LOG_FILE_MAX_SIZE:-70 MB}
      - SQL_ECHO=${SQL_ECHO:-false}
      - TOKEN_CACHE_TTL_MIN_HOURS=${TOKEN_CACHE_TTL_MIN_HOURS:-5}
      - TOKEN_CACHE_TTL_MAX_HOURS=${TOKEN_CACHE_TTL_MAX_HOURS:-10}
      - TZ=Asia/Shanghai
    volumes:
      - ./xianyu_auto_reply/logs/websocket:/app/websocket/logs
      - ./xianyu_auto_reply/sqlite:/app/data
      - ./xianyu_auto_reply/static:/app/static
      - ./xianyu_auto_reply/browser_data:/app/browser_data
    networks:
      - xianyu-network
    depends_on:
      backend-web:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8090/health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 60s

  # Scheduler 服务
  scheduler:
    image: ${IMAGE_REGISTRY:-registry.cn-shanghai.aliyuncs.com/zhinian-software}/xianyu-scheduler:${IMAGE_TAG:-latest}
    container_name: xianyu-scheduler
    restart: unless-stopped
    environment:
      - ENVIRONMENT=production
      - DB_TYPE=mysql
      - REDIS_ENABLED=true
      - SQLITE_PATH=/app/data/xianyu.db
      - MYSQL_HOST=${MYSQL_HOST:-}
      - MYSQL_PORT=${MYSQL_PORT:-3306}
      - MYSQL_USER=${MYSQL_USER:-xianyu}
      - MYSQL_PASSWORD=${MYSQL_PASSWORD:-xianyu@2026}
      - MYSQL_DATABASE=${MYSQL_DATABASE:-xianyu_data}
      - DB_POOL_SIZE=${SCHEDULER_DB_POOL_SIZE:-800}
      - DB_MAX_OVERFLOW=${SCHEDULER_DB_MAX_OVERFLOW:-30}
      - DB_POOL_TIMEOUT=${DB_POOL_TIMEOUT:-30}
      - DB_POOL_RECYCLE=${DB_POOL_RECYCLE:-1800}
      - DB_POOL_PRE_PING=${DB_POOL_PRE_PING:-true}
      - DB_POOL_USE_LIFO=${DB_POOL_USE_LIFO:-true}
      - DB_CONNECT_TIMEOUT=${DB_CONNECT_TIMEOUT:-10}
      - REDIS_HOST=${REDIS_HOST:-}
      - REDIS_PORT=${REDIS_PORT:-6379}
      - REDIS_USERNAME=${REDIS_USERNAME:-}
      - REDIS_PASSWORD=${REDIS_PASSWORD-xianyu@2026}
      - REDIS_DB=${REDIS_DB:-0}
      - REDIS_POOL_SIZE=${REDIS_POOL_SIZE:-800}
      - REDIS_SOCKET_TIMEOUT=${REDIS_SOCKET_TIMEOUT:-5}
      - REDIS_SOCKET_CONNECT_TIMEOUT=${REDIS_SOCKET_CONNECT_TIMEOUT:-3}
      - REDIS_SOCKET_KEEPALIVE=${REDIS_SOCKET_KEEPALIVE:-true}
      - REDIS_SOCKET_KEEPALIVE_IDLE=${REDIS_SOCKET_KEEPALIVE_IDLE:-60}
      - REDIS_SOCKET_KEEPALIVE_INTERVAL=${REDIS_SOCKET_KEEPALIVE_INTERVAL:-10}
      - REDIS_SOCKET_KEEPALIVE_COUNT=${REDIS_SOCKET_KEEPALIVE_COUNT:-3}
      - REDIS_HEALTH_CHECK_INTERVAL=${REDIS_HEALTH_CHECK_INTERVAL:-30}
      - REDIS_PROTOCOL=${REDIS_PROTOCOL:-2}
      - REDIS_STARTUP_MAX_RETRIES=${REDIS_STARTUP_MAX_RETRIES:-5}
      - REDIS_STARTUP_RETRY_BASE_DELAY=${REDIS_STARTUP_RETRY_BASE_DELAY:-1}
      - REDIS_STARTUP_RETRY_CAP_DELAY=${REDIS_STARTUP_RETRY_CAP_DELAY:-10}
      - SCHEDULER_PORT=8091
      - HOST=0.0.0.0
      - REDELIVERY_INTERVAL=${REDELIVERY_INTERVAL:-5}
      - RATE_INTERVAL=${RATE_INTERVAL:-20}
      - WEBSOCKET_SERVICE_URL=http://websocket:8090
      - BACKEND_WEB_SERVICE_URL=http://backend-web:8089
      - INTERNAL_API_TOKEN=${INTERNAL_API_TOKEN:-}
      - STATIC_DIR=/app/static
      - BACKUP_DIR=/app/backups
      - LOG_LEVEL=${LOG_LEVEL:-INFO}
      - LOG_FILE_MAX_SIZE=${LOG_FILE_MAX_SIZE:-70 MB}
      - SQL_ECHO=${SQL_ECHO:-false}
      - TZ=Asia/Shanghai
    volumes:
      - ./xianyu_auto_reply/logs/scheduler:/app/scheduler/logs
      - ./xianyu_auto_reply/sqlite:/app/data
      - ./xianyu_auto_reply/static:/app/static:ro
      - ./xianyu_auto_reply/backups:/app/backups
    networks:
      - xianyu-network
    depends_on:
      websocket:
        condition: service_healthy
      backend-web:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8091/health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 60s

  # 前端服务
  frontend:
    image: ${IMAGE_REGISTRY:-registry.cn-shanghai.aliyuncs.com/zhinian-software}/xianyu-frontend:${IMAGE_TAG:-latest}
    container_name: xianyu-frontend
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
      - FRONTEND_BIND_ADDRESS=${FRONTEND_BIND_ADDRESS:-0.0.0.0}
    ports:
      - "${FRONTEND_BIND_ADDRESS:-0.0.0.0}:${FRONTEND_PORT:-9000}:80"
    networks:
      xianyu-network:
        ipv4_address: ${FRONTEND_IPV4_ADDRESS:-172.30.56.10}
    depends_on:
      backend-web:
        condition: service_healthy

networks:
  xianyu-network:
    driver: bridge
    ipam:
      config:
        - subnet: ${XIANYU_NETWORK_SUBNET:-172.30.56.0/24}
COMPOSEEOF
"${DC_CMD[@]}" config --quiet
echo -e "${GREEN}✓ docker-compose.remote.yml 已生成${NC}"
echo ""

# ========== 校验远程连接配置 ==========
check_remote_host() {
    local key="$1" host="$2" placeholder="$3"
    if [ -z "$host" ] || [ "$host" = "$placeholder" ]; then
        echo -e "${RED}错误: 请先在 $ENV_FILE 中填写真实的 $key${NC}"
        exit 1
    fi
    case "$host" in
        localhost|127.0.0.1|::1)
            echo -e "${YELLOW}[警告] $key=$host 指向容器自身；若在宿主机，请改用容器可访问的宿主机地址。${NC}"
            ;;
    esac
}

if [ "$DB_TYPE" = mysql ]; then
    mysql_host=${MYSQL_HOST-$(read_env_setting MYSQL_HOST)}
    check_remote_host MYSQL_HOST "$mysql_host" your-remote-mysql-host
    echo -e "${CYAN}[信息] 远程 MySQL: $mysql_host${NC}"
else
    echo -e "${CYAN}[信息] 数据库：本机持久化 SQLite${NC}"
fi
if [ "$REDIS_ENABLED" = true ]; then
    redis_host=${REDIS_HOST-$(read_env_setting REDIS_HOST)}
    check_remote_host REDIS_HOST "$redis_host" your-remote-redis-host
    echo -e "${CYAN}[信息] 远程 Redis: $redis_host${NC}"
else
    echo -e "${CYAN}[信息] Redis 已关闭${NC}"
fi
echo ""

# ========== 创建挂载目录 ==========
mkdir -p \
    "$WORK_DIR/xianyu_auto_reply/sqlite" \
    "$WORK_DIR/xianyu_auto_reply/logs/backend_web" \
    "$WORK_DIR/xianyu_auto_reply/logs/websocket" \
    "$WORK_DIR/xianyu_auto_reply/logs/scheduler" \
    "$WORK_DIR/xianyu_auto_reply/static" \
    "$WORK_DIR/xianyu_auto_reply/backups" \
    "$WORK_DIR/xianyu_auto_reply/browser_data"

# ========== 部署 ==========
echo -e "${YELLOW}步骤 1/3: 拉取最新镜像（旧容器保持运行，减少停机时间）...${NC}"
"${DC_CMD[@]}" pull
echo -e "${GREEN}✓ 镜像拉取完成${NC}"

echo ""
echo -e "${YELLOW}步骤 2/3: 停止旧容器（仅本项目）...${NC}"
"${DC_CMD[@]}" down --remove-orphans
echo -e "${GREEN}✓ 旧容器已清理${NC}"

echo ""
echo -e "${YELLOW}步骤 3/3: 启动服务...${NC}"
"${DC_CMD[@]}" up -d
echo -e "${GREEN}✓ 服务已启动${NC}"

echo ""
echo "[信息] 等待服务启动..."
sleep 15
"${DC_CMD[@]}" ps

# 读取端口配置
frontend_port=$(grep -E "^FRONTEND_PORT=" "$ENV_FILE" 2>/dev/null | cut -d '=' -f2 | tr -d '\r' || echo "9000")
backend_web_port=$(grep -E "^BACKEND_WEB_PORT=" "$ENV_FILE" 2>/dev/null | cut -d '=' -f2 | tr -d '\r' || echo "8089")
websocket_port=$(grep -E "^WEBSOCKET_PORT=" "$ENV_FILE" 2>/dev/null | cut -d '=' -f2 | tr -d '\r' || echo "8090")
scheduler_port=$(grep -E "^SCHEDULER_PORT=" "$ENV_FILE" 2>/dev/null | cut -d '=' -f2 | tr -d '\r' || echo "8091")

frontend_port="${frontend_port:-9000}"
backend_web_port="${backend_web_port:-8089}"
websocket_port="${websocket_port:-8090}"
scheduler_port="${scheduler_port:-8091}"

echo ""
echo -e "${GREEN}=========================================="
echo "  部署完成！"
echo "==========================================${NC}"
echo ""
echo "服务访问地址："
echo "  宿主机反代目标: http://127.0.0.1:${frontend_port}"
echo "  后端 / WebSocket / Scheduler: 仅项目容器网络访问"
echo "  公网直连（需对外绑定并放行端口）: http://服务器公网IP:${frontend_port}"
echo ""
echo "常用命令："
echo "  查看日志: ${printable_compose}logs -f"
echo "  停止服务: ${printable_compose}down"
echo "  重启服务: ${printable_compose}restart"
echo ""
