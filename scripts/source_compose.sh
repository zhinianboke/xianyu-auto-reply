#!/bin/bash
# 源码部署公共入口：加载数据库和 Redis 选项，构建 Docker Compose 参数。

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
    if [ "$REDIS_ENABLED" = true ]; then
        redis_username=$(printf '%s' "${REDIS_USERNAME-$(read_env_setting REDIS_USERNAME)}" |
            sed -E "s/^[[:space:]]+//; s/[[:space:]]+$//; s/^['\"](.*)['\"]$/\1/")
        case "$redis_username" in
            ''|default) ;;
            *)
                printf '[ERROR] Built-in Redis supports only the default ACL user; set REDIS_USERNAME empty or default. Use remote Redis deployment for other ACL users.\n' >&2
                exit 1
                ;;
        esac
    fi
    export DB_TYPE REDIS_ENABLED
}

configure_compose() {
    resolve_storage_settings
    read -r -a DC_CMD <<< "$DC"
    DC_CMD+=(-f "$COMPOSE_FILE")
    if [ -f "$ENV_FILE" ]; then
        DC_CMD+=(--env-file "$ENV_FILE")
    fi
    if [ "$DB_TYPE" = sqlite ]; then
        DC_CMD+=(-f "$WORK_DIR/docker-compose.sqlite.yml")
        COMPOSE_PROFILES=
        export COMPOSE_PROFILES
        if [ "$REDIS_ENABLED" = true ]; then
            DC_CMD+=(-f "$WORK_DIR/docker-compose.sqlite-redis.yml" --profile redis)
        fi
    fi
    "${DC_CMD[@]}" config --quiet || {
        echo -e "${RED}错误: Compose 配置验证失败，请检查 .env；SQLite 源码 Docker 部署需要 Compose 2.20.0 或以上版本。${NC}"
        exit 1
    }
}

# 已禁用的 profile 可能仍拥有旧容器，显式停止但保留数据卷。
stop_disabled_storage() {
    if [ "$DB_TYPE" = sqlite ]; then
        "${DC_CMD[@]}" --profile mysql stop mysql
    fi
    if [ "$REDIS_ENABLED" = false ]; then
        "${DC_CMD[@]}" --profile redis stop redis
    fi
}
