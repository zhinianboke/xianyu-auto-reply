#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use sqlx::mysql::MySqlConnectOptions;
use sqlx::sqlite::SqliteConnectOptions;
use sqlx::{Connection, MySqlConnection};
use std::fs;
use std::path::PathBuf;
use std::time::Duration;
use tauri::Manager;
use tokio::io::{AsyncReadExt, AsyncWriteExt, BufReader, AsyncBufReadExt};
use tokio::net::TcpStream;

mod local_services;

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupConfig {
    db_type: String,
    #[serde(default = "default_sqlite_path")]
    sqlite_path: String,
    #[serde(default)]
    mysql_host: String,
    #[serde(default = "default_mysql_port")]
    mysql_port: u16,
    #[serde(default)]
    mysql_user: String,
    #[serde(default)]
    mysql_password: String,
    #[serde(default)]
    mysql_database: String,
    #[serde(default)]
    redis_host: String,
    #[serde(default = "default_redis_port")]
    redis_port: u16,
    #[serde(default)]
    redis_username: String,
    #[serde(default)]
    redis_password: String,
    #[serde(default)]
    redis_db: u32,
    #[serde(default)]
    redis_enabled: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupStatus {
    configured: bool,
    config: Option<SetupConfig>,
}

fn default_sqlite_path() -> String {
    "data/xianyu.db".to_string()
}
fn default_mysql_port() -> u16 {
    3306
}
fn default_redis_port() -> u16 {
    6379
}

fn resolve_sqlite_path(app: &tauri::AppHandle, configured_path: &str) -> Result<PathBuf, String> {
    let trimmed = configured_path.trim();
    if trimmed.is_empty() || trimmed == ":memory:" || trimmed.starts_with("file:") || trimmed.contains(['\r', '\n']) {
        return Err("请填写有效的 SQLite 数据库文件路径".to_string());
    }
    let path = PathBuf::from(trimmed);
    let resolved = if path.is_absolute() {
        path
    } else {
        app.path()
            .app_data_dir()
            .map_err(|_| "无法定位应用数据目录".to_string())?
            .join(path)
    };
    if let Some(parent) = resolved.parent() {
        fs::create_dir_all(parent).map_err(|_| "无法创建 SQLite 数据目录，请检查目录权限".to_string())?;
    }
    Ok(resolved)
}

fn config_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let base = app.path().app_config_dir().map_err(|_| "无法定位应用配置目录".to_string())?;
    fs::create_dir_all(&base).map_err(|_| "无法创建应用配置目录，请检查目录权限".to_string())?;
    Ok(base.join("connection.json"))
}

pub(crate) fn service_data_root(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let base = app.path().app_data_dir().map_err(|_| "无法定位应用数据目录".to_string())?;
    fs::create_dir_all(&base).map_err(|_| "无法创建应用数据目录，请检查目录权限".to_string())?;
    Ok(base)
}

#[tauri::command]
fn get_setup_status(app: tauri::AppHandle) -> Result<SetupStatus, String> {
    let path = config_path(&app)?;
    match fs::read_to_string(path) {
        Ok(contents) => {
            let config: SetupConfig = serde_json::from_str(&contents)
                .map_err(|_| "已保存的连接配置格式无效，请重新配置".to_string())?;
            Ok(SetupStatus { configured: true, config: Some(config) })
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            Ok(SetupStatus { configured: false, config: None })
        }
        Err(_) => Err("无法读取连接配置，请检查应用配置目录权限".to_string()),
    }
}

fn validate_mysql_fields(host: &str, user: &str, database: &str, port: u16) -> Result<(), String> {
    if host.trim().is_empty() || user.trim().is_empty() || database.trim().is_empty() || port == 0 {
        return Err("请完整填写 MySQL 主机、端口、用户名和数据库名".to_string());
    }
    Ok(())
}

fn mysql_options(config: &SetupConfig) -> Result<MySqlConnectOptions, String> {
    validate_mysql_fields(&config.mysql_host, &config.mysql_user, &config.mysql_database, config.mysql_port)?;
    Ok(MySqlConnectOptions::new()
        .host(config.mysql_host.trim())
        .port(config.mysql_port)
        .username(config.mysql_user.trim())
        .password(&config.mysql_password)
        .database(config.mysql_database.trim()))
}

async fn check_mysql(config: &SetupConfig) -> Result<(), String> {
    let options = mysql_options(config)?;
    let mut connection = tokio::time::timeout(
        Duration::from_secs(12),
        MySqlConnection::connect_with(&options),
    )
    .await
    .map_err(|_| "MySQL 连接超时，请检查地址、端口和网络".to_string())?
    .map_err(|_| "MySQL 连接失败，请检查主机、端口、账号、密码及数据库名".to_string())?;
    tokio::time::timeout(
        Duration::from_secs(5),
        sqlx::query("SELECT 1").execute(&mut connection),
    )
        .await
        .map_err(|_| "MySQL 连通性检查超时".to_string())?
        .map_err(|_| "MySQL 已连接，但执行连通性检查失败".to_string())?;
    connection.close().await.map_err(|_| "MySQL 连接关闭失败".to_string())?;
    Ok(())
}

fn redis_endpoint(config: &SetupConfig) -> Result<(String, u16), String> {
    if config.redis_host.trim().is_empty() || config.redis_port == 0 {
        return Err("请完整填写 Redis 主机和有效端口".to_string());
    }
    Ok((config.redis_host.trim().to_string(), config.redis_port))
}

fn redis_command(parts: &[&[u8]]) -> Vec<u8> {
    let mut command = format!("*{}\r\n", parts.len()).into_bytes();
    for part in parts {
        command.extend_from_slice(format!("${}\r\n", part.len()).as_bytes());
        command.extend_from_slice(part);
        command.extend_from_slice(b"\r\n");
    }
    command
}

async fn redis_round_trip(stream: &mut BufReader<TcpStream>, command: Vec<u8>, expected: &[u8]) -> Result<(), String> {
    tokio::time::timeout(Duration::from_secs(5), stream.get_mut().write_all(&command))
        .await
        .map_err(|_| "Redis 请求发送超时".to_string())?
        .map_err(|_| "Redis 请求发送失败".to_string())?;
    let mut response = Vec::new();
    let size = tokio::time::timeout(Duration::from_secs(5), stream.take(4096).read_until(b'\n', &mut response))
        .await
        .map_err(|_| "Redis 响应读取超时".to_string())?
        .map_err(|_| "Redis 响应读取失败".to_string())?;
    if size == 0 { return Err("Redis 连接已关闭".to_string()); }
    if response.first() == Some(&b'-') { return Err("Redis 认证或命令执行失败".to_string()); }
    if response != expected { return Err("Redis 未返回预期响应".to_string()); }
    Ok(())
}

async fn check_redis(config: &SetupConfig) -> Result<(), String> {
    let (host, port) = redis_endpoint(config)?;
    let stream = tokio::time::timeout(Duration::from_secs(12), TcpStream::connect((host.as_str(), port)))
        .await.map_err(|_| "Redis 连接超时，请检查地址、端口和网络".to_string())?
        .map_err(|_| "Redis 连接失败，请检查主机、端口、账号和密码".to_string())?;
    let mut stream = BufReader::new(stream);
    if !config.redis_username.trim().is_empty() || !config.redis_password.is_empty() {
        let auth = if config.redis_username.trim().is_empty() {
            redis_command(&[b"AUTH", config.redis_password.as_bytes()])
        } else {
            redis_command(&[b"AUTH", config.redis_username.as_bytes(), config.redis_password.as_bytes()])
        };
        redis_round_trip(&mut stream, auth, b"+OK\r\n").await?;
    }
    if config.redis_db > 0 {
        redis_round_trip(&mut stream, redis_command(&[b"SELECT", config.redis_db.to_string().as_bytes()]), b"+OK\r\n").await?;
    }
    redis_round_trip(&mut stream, redis_command(&[b"PING"]), b"+PONG\r\n").await
}

fn write_service_env(
    root: &std::path::Path,
    config: &SetupConfig,
) -> Result<Vec<(PathBuf, Option<PathBuf>)>, String> {
    let services = ["backend-web", "websocket", "scheduler"];
    fs::create_dir_all(root).map_err(|_| "无法创建应用数据目录，请检查目录权限".to_string())?;
    let shared_static = root.join("static");
    let shared_backups = root.join("backups");
    let shared_logs = root.join("logs");
    fs::create_dir_all(&shared_static).map_err(|_| "无法创建静态文件目录，请检查目录权限".to_string())?;
    fs::create_dir_all(&shared_backups).map_err(|_| "无法创建备份目录，请检查目录权限".to_string())?;
    fs::create_dir_all(&shared_logs).map_err(|_| "无法创建日志目录，请检查目录权限".to_string())?;
    let mut pending = Vec::with_capacity(services.len());
    for service in services {
        fs::create_dir_all(root.join(service))
            .map_err(|_| format!("无法创建 {} 配置目录", service))?;
    }
    let suffix = format!("{}.{}.tmp", std::process::id(), std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH).map_err(|_| "系统时间无效，无法保存服务配置".to_string())?.as_nanos());
    for service in services {
        let dir = root.join(service);
        let path = dir.join(".env");
        let service_logs = shared_logs.join(service);
        fs::create_dir_all(&service_logs)
            .map_err(|_| format!("无法创建 {} 日志目录，请检查目录权限", service))?;
        let redis_host = if config.redis_host.trim().is_empty() { "127.0.0.1" } else { config.redis_host.trim() };
        let redis_password = config.redis_password.replace('\n', "").replace('\r', "");
        let mysql_host = config.mysql_host.trim();
        let mysql_user = config.mysql_user.trim();
        let mysql_password = config.mysql_password.replace('\n', "").replace('\r', "");
        let mysql_database = config.mysql_database.trim();
        let content = format!(
            "DB_TYPE={}\nSQLITE_PATH={}\nREDIS_ENABLED={}\nMYSQL_HOST={}\nMYSQL_PORT={}\nMYSQL_USER={}\nMYSQL_PASSWORD={}\nMYSQL_DATABASE={}\nREDIS_HOST={}\nREDIS_PORT={}\nREDIS_USERNAME={}\nREDIS_PASSWORD={}\nREDIS_DB={}\nSTATIC_DIR={}\nBACKUP_DIR={}\nLOG_DIR={}\n",
            dotenv_value(&config.db_type),
            dotenv_value(&config.sqlite_path),
            dotenv_value(if config.db_type == "mysql" && config.redis_enabled { "true" } else { "false" }),
            dotenv_value(mysql_host),
            dotenv_value(&config.mysql_port.to_string()),
            dotenv_value(mysql_user),
            dotenv_value(&mysql_password),
            dotenv_value(mysql_database),
            dotenv_value(redis_host),
            dotenv_value(&config.redis_port.to_string()),
            dotenv_value(config.redis_username.trim()),
            dotenv_value(&redis_password),
            dotenv_value(&config.redis_db.to_string()),
            dotenv_value(&shared_static.to_string_lossy()),
            dotenv_value(&shared_backups.to_string_lossy()),
            dotenv_value(&service_logs.to_string_lossy()),
        );
        let content = match merge_env_content(&path, &content) {
            Ok(content) => content,
            Err(error) => {
                for (_, pending_temp) in &pending {
                    let _ = fs::remove_file(pending_temp);
                }
                return Err(error);
            }
        };
        let temp = dir.join(format!(".env.setup.{}", suffix));
        if let Err(error) = fs::write(&temp, content) {
            let _ = fs::remove_file(&temp);
            for (_, pending_temp) in &pending {
                let _ = fs::remove_file(pending_temp);
            }
            return Err(format!("无法写入 {} 的数据库配置：{}", service, error));
        }
        pending.push((path, temp));
    }

    let mut replaced: Vec<(PathBuf, Option<PathBuf>)> = Vec::with_capacity(pending.len());
    let mut pending = pending.into_iter();
    while let Some((path, temp)) = pending.next() {
        let backup = if path.exists() {
            let backup = path.with_file_name(format!(".env.setup.{}.bak", suffix));
            if let Err(error) = fs::rename(&path, &backup) {
                rollback_service_env(&replaced);
                let _ = fs::remove_file(&temp);
                for (_, pending_temp) in pending {
                    let _ = fs::remove_file(pending_temp);
                }
                return Err(format!("无法备份现有服务配置：{}", error));
            }
            Some(backup)
        } else {
            None
        };
        if let Err(error) = fs::rename(&temp, &path) {
            if let Some(existing) = &backup {
                let _ = fs::rename(existing, &path);
            }
            rollback_service_env(&replaced);
            let _ = fs::remove_file(&temp);
            for (_, pending_temp) in pending {
                let _ = fs::remove_file(pending_temp);
            }
            return Err(format!("无法保存服务数据库配置：{}", error));
        }
        replaced.push((path, backup));
    }
    Ok(replaced)
}

fn dotenv_value(value: &str) -> String {
    format!("'{}'", value.replace('\\', "\\\\").replace('\'', "\\'").replace('\n', "").replace('\r', ""))
}

fn merge_env_content(path: &std::path::Path, updates: &str) -> Result<String, String> {
    let mut replacements = Vec::new();
    for line in updates.lines() {
        let Some((key, value)) = line.split_once('=') else { continue };
        replacements.push((key.to_string(), value.to_string()));
    }
    let existing = match fs::read_to_string(path) {
        Ok(contents) => contents,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => String::new(),
        Err(error) => return Err(format!("无法读取现有服务配置：{}", error)),
    };
    let mut output = String::new();
    let mut written = HashSet::new();
    for line in existing.lines() {
        let trimmed = line.trim_start();
        let assignment = trimmed
            .strip_prefix("export")
            .filter(|rest| rest.starts_with([' ', '\t']))
            .unwrap_or(trimmed);
        let key = assignment.split_once('=').map(|(key, _)| key.trim().trim_matches('\''));
        if let Some((key, value)) = key.and_then(|key| replacements.iter().find(|(candidate, _)| candidate == key)) {
            output.push_str(key);
            output.push('=');
            output.push_str(value);
            written.insert(key.as_str());
        } else {
            output.push_str(line);
        }
        output.push('\n');
    }
    for (key, value) in &replacements {
        if !written.contains(key.as_str()) {
            output.push_str(key);
            output.push('=');
            output.push_str(value);
            output.push('\n');
        }
    }
    Ok(output)
}

fn rollback_service_env(replaced: &[(PathBuf, Option<PathBuf>)]) {
    for (path, backup) in replaced.iter().rev() {
        let _ = fs::remove_file(path);
        if let Some(backup) = backup {
            let _ = fs::rename(backup, path);
        }
    }
}

#[tauri::command]
async fn test_mysql(config: SetupConfig) -> Result<String, String> {
    check_mysql(&config).await?;
    Ok("MySQL 连接成功".to_string())
}

#[tauri::command]
async fn test_redis(config: SetupConfig) -> Result<String, String> {
    check_redis(&config).await?;
    Ok("Redis 连接成功".to_string())
}

async fn check_sqlite_path(path: &std::path::Path) -> Result<(), String> {
    let options = SqliteConnectOptions::new()
        .filename(path)
        .create_if_missing(true);
    let mut connection = tokio::time::timeout(
        Duration::from_secs(10),
        sqlx::SqliteConnection::connect_with(&options),
    )
    .await
    .map_err(|_| "SQLite 数据库检查超时".to_string())?
    .map_err(|_| "无法创建或打开 SQLite 数据库，请检查路径和目录权限".to_string())?;
    tokio::time::timeout(Duration::from_secs(5), async {
        // 校验实际数据库文件并取得写锁；不改动已有表或记录。
        sqlx::query("SELECT name FROM sqlite_schema LIMIT 1").fetch_optional(&mut connection).await?;
        sqlx::query("BEGIN IMMEDIATE").execute(&mut connection).await?;
        sqlx::query("ROLLBACK").execute(&mut connection).await
    })
    .await
    .map_err(|_| "SQLite 数据库读写检查超时".to_string())?
    .map_err(|_| "SQLite 数据库读写检查失败".to_string())?;
    connection
        .close()
        .await
        .map_err(|_| "SQLite 数据库连接关闭失败".to_string())?;
    Ok(())
}

#[tauri::command]
async fn finish_setup(app: tauri::AppHandle, config: SetupConfig) -> Result<String, String> {
    let mut config = config;
    match config.db_type.as_str() {
        "sqlite" => {
            let sqlite_path = resolve_sqlite_path(&app, &config.sqlite_path)?;
            check_sqlite_path(&sqlite_path).await?;
            config.sqlite_path = sqlite_path.to_string_lossy().into_owned();
        }
        "mysql" => {
            check_mysql(&config).await?;
            if config.redis_enabled {
                check_redis(&config).await?;
            }
        }
        _ => return Err("数据库类型无效，请重新选择".to_string()),
    }
    if config.db_type == "mysql" && !config.redis_enabled {
        return Err("MySQL 模式需要启用 Redis".to_string());
    }
    let path = config_path(&app)?;
    let suffix = format!(
        "{}.{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_err(|_| "系统时间无效，无法保存服务配置".to_string())?
            .as_nanos()
    );
    let temp = path.with_file_name(format!("connection.json.{}.tmp", suffix));
    let contents = serde_json::to_vec_pretty(&config).map_err(|_| "配置序列化失败".to_string())?;
    if fs::write(&temp, contents).is_err() {
        let _ = fs::remove_file(&temp);
        return Err("配置保存失败，请检查应用配置目录权限".to_string());
    }
    let project_root = match service_data_root(&app) {
        Ok(project_root) => project_root,
        Err(error) => {
            let _ = fs::remove_file(&temp);
            return Err(error);
        }
    };
    let replaced = match write_service_env(&project_root, &config) {
        Ok(replaced) => replaced,
        Err(error) => {
            let _ = fs::remove_file(&temp);
            return Err(error);
        }
    };
    let backup = path.with_file_name(format!("connection.json.{}.bak", suffix));
    if path.exists() {
        if let Err(error) = fs::rename(&path, &backup) {
            rollback_service_env(&replaced);
            let _ = fs::remove_file(&temp);
            return Err(format!("无法备份已有连接配置：{}", error));
        }
    }
    if let Err(error) = fs::rename(&temp, &path) {
        if backup.exists() {
            let _ = fs::rename(&backup, &path);
        }
        rollback_service_env(&replaced);
        let _ = fs::remove_file(&temp);
        return Err(format!("配置写入失败，请关闭其他正在使用该配置的应用后重试：{}", error));
    }
    for (_, backup) in replaced {
        if let Some(backup) = backup {
            let _ = fs::remove_file(backup);
        }
    }
    if backup.exists() {
        let _ = fs::remove_file(backup);
    }
    Ok("连接配置已保存".to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![get_setup_status, test_mysql, test_redis, finish_setup, local_services::start_local_services, local_services::local_services_running, local_services::restart_local_service])
        .build(tauri::generate_context!())
        .expect("Tauri desktop application failed")
        .run(|_, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                local_services::stop_on_exit();
            }
        });
}

fn main() {
    run();
}


