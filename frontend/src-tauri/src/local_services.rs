use std::fs;
use std::path::Path;
use std::time::Duration;
use tauri::Manager;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::process::{Child, Command};
use tokio::sync::Mutex;
use std::sync::OnceLock;

use crate::service_data_root;

struct LocalServices {
    processes: Vec<Child>,
}

static LOCAL_SERVICES: OnceLock<Mutex<LocalServices>> = OnceLock::new();
// 桌面前端 URL 与 CSP 使用这组固定回环端口；不读取单个服务的独立端口覆盖。
const SERVICES: [(&str, &str, u16); 3] = [
    ("backend-web", "BACKEND_WEB_PORT", 8089),
    ("websocket", "WEBSOCKET_PORT", 8090),
    ("scheduler", "SCHEDULER_PORT", 8091),
];

fn service_state() -> &'static Mutex<LocalServices> {
    LOCAL_SERVICES.get_or_init(|| Mutex::new(LocalServices { processes: Vec::new() }))
}

fn hide_service_console(command: &mut Command) {
    #[cfg(windows)]
    command.creation_flags(0x0800_0000);
}

async fn spawn_service(resource_root: &Path, data_root: &Path, index: usize) -> Result<Child, String> {
    let Some((name, port_variable, port)) = SERVICES.get(index).copied() else {
        return Err("本机服务编号无效".to_string());
    };
    let service_dir = data_root.join(name);
    let entry_path = resource_root.join(name).join("main.py");
    let python = resource_root.join("python.exe");
    let mut command = Command::new(python);
    command
        .args(["-u", "-X", "utf8"])
        .arg(entry_path)
        .current_dir(&service_dir)
        // 用向导写入 AppData 的 .env；禁止父 Windows 环境覆盖其数据库/Redis 配置。
        .env_remove("DB_TYPE")
        .env_remove("SQLITE_PATH")
        .env_remove("REDIS_ENABLED")
        .env_remove("MYSQL_HOST")
        .env_remove("MYSQL_PORT")
        .env_remove("MYSQL_USER")
        .env_remove("MYSQL_PASSWORD")
        .env_remove("MYSQL_DATABASE")
        .env_remove("SYNC_DRIVER")
        .env_remove("ASYNC_DRIVER")
        .env_remove("DB_POOL_SIZE")
        .env_remove("DB_MAX_OVERFLOW")
        .env_remove("DB_POOL_TIMEOUT")
        .env_remove("DB_POOL_RECYCLE")
        .env_remove("DB_POOL_PRE_PING")
        .env_remove("DB_POOL_USE_LIFO")
        .env_remove("DB_CONNECT_TIMEOUT")
        .env_remove("REDIS_HOST")
        .env_remove("REDIS_PORT")
        .env_remove("REDIS_USERNAME")
        .env_remove("REDIS_PASSWORD")
        .env_remove("REDIS_DB")
        .env_remove("REDIS_POOL_SIZE")
        .env_remove("REDIS_SOCKET_TIMEOUT")
        .env_remove("REDIS_SOCKET_CONNECT_TIMEOUT")
        .env_remove("REDIS_SOCKET_KEEPALIVE")
        .env_remove("REDIS_SOCKET_KEEPALIVE_IDLE")
        .env_remove("REDIS_SOCKET_KEEPALIVE_INTERVAL")
        .env_remove("REDIS_SOCKET_KEEPALIVE_COUNT")
        .env_remove("REDIS_HEALTH_CHECK_INTERVAL")
        .env_remove("REDIS_PROTOCOL")
        .env_remove("REDIS_STARTUP_MAX_RETRIES")
        .env_remove("REDIS_STARTUP_RETRY_BASE_DELAY")
        .env_remove("REDIS_STARTUP_RETRY_CAP_DELAY")
        .env_remove("STATIC_DIR")
        .env_remove("BACKUP_DIR")
        .env_remove("LOG_DIR")
        .env_remove("FRONTEND_SERVICE_URL")
        .env_remove("FRONTEND_PUBLIC_URL")
        .env_remove("BACKEND_WEB_PUBLIC_URL")
        .env("PLAYWRIGHT_BROWSERS_PATH", resource_root.join("ms-playwright"))
        .env("HOST", "127.0.0.1")
        .env(port_variable, port.to_string())
        .env("BACKEND_WEB_SERVICE_URL", "http://127.0.0.1:8089")
        .env("WEBSOCKET_SERVICE_URL", "http://127.0.0.1:8090")
        .env("SCHEDULER_SERVICE_URL", "http://127.0.0.1:8091")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .kill_on_drop(true);
    hide_service_console(&mut command);
    let child = command
        .spawn()
        .map_err(|_| format!("无法启动 {} 服务，请检查安装文件和服务配置", name))?;
    Ok(child)
}


fn copy_missing_files(source: &std::path::Path, destination: &std::path::Path) -> Result<(), String> {
    let entries = fs::read_dir(source)
        .map_err(|_| "安装包缺少默认静态资源目录，请重新安装应用".to_string())?;
    fs::create_dir_all(destination)
        .map_err(|_| "无法创建静态文件目录，请检查应用数据目录权限".to_string())?;
    for entry in entries {
        let entry = entry.map_err(|_| "读取默认静态资源失败".to_string())?;
        let source_path = entry.path();
        let destination_path = destination.join(entry.file_name());
        let metadata = entry.metadata().map_err(|_| "读取默认静态资源信息失败".to_string())?;
        if metadata.is_dir() {
            copy_missing_files(&source_path, &destination_path)?;
        } else if metadata.is_file() && !destination_path.exists() {
            fs::copy(&source_path, &destination_path)
                .map_err(|_| "复制默认静态资源失败，请检查应用数据目录权限".to_string())?;
        }
    }
    Ok(())
}


#[tauri::command]
pub async fn start_local_services(app: tauri::AppHandle) -> Result<String, String> {
    let mut state = service_state().lock().await;
    if state.processes.len() == SERVICES.len() && check_children(&mut state.processes).is_ok() {
        return Ok("本机服务已启动".to_string());
    }
    stop_local_children(&mut state.processes).await;
    let resource_root = app.path().resource_dir().map_err(|_| "无法定位应用安装目录".to_string())?;
    let data_root = service_data_root(&app)?;
    copy_missing_files(&resource_root.join("default_static"), &data_root.join("static"))?;
    let python = resource_root.join("python.exe");
    if !python.is_file() {
        return Err("安装目录缺少内置 Python 运行时".to_string());
    }
    for (name, _, port) in SERVICES {
        let service_dir = data_root.join(name);
        let env_file = service_dir.join(".env");
        if !env_file.is_file() {
            return Err(format!("{} 服务的数据库配置不存在，请重新完成连接向导", name));
        }
        let entry_path = resource_root.join(name).join("main.py");
        if !entry_path.is_file() {
            return Err(format!("安装目录缺少 {} 服务入口", name));
        }
        if matches!(
            tokio::time::timeout(Duration::from_millis(300), TcpStream::connect(("127.0.0.1", port))).await,
            Ok(Ok(_))
        ) {
            return Err(format!("{} 服务端口 {} 已被占用，请关闭占用程序后重试", name, port));
        }
    }
    // Backend-Web 先建表和生成服务令牌；其他两项启动时只读取这些数据。
    for (index, (name, _, port)) in SERVICES.iter().copied().enumerate() {
        let child = match spawn_service(&resource_root, &data_root, index).await {
            Ok(child) => child,
            Err(_) => {
                stop_local_children(&mut state.processes).await;
                return Err(format!("无法启动 {} 服务，请检查安装文件和服务配置", name));
            }
        };
        state.processes.push(child);
        let ready = tokio::time::timeout(Duration::from_secs(60), async {
            loop {
                check_children(&mut state.processes)?;
                if service_health_check(port).await {
                    return check_children(&mut state.processes);
                }
                tokio::time::sleep(Duration::from_millis(250)).await;
            }
        }).await;
        let failure = match ready {
            Ok(Ok(())) => None,
            Ok(Err(message)) => Some(message),
            Err(_) => Some(format!("{} 服务未在 60 秒内就绪，请检查该服务日志", name)),
        };
        if let Some(message) = failure {
            stop_local_children(&mut state.processes).await;
            return Err(format!("{}，已停止本轮启动的其他本机服务", message));
        }
    }
    Ok("本机服务已启动".to_string())
}

#[tauri::command]
pub async fn restart_local_service(app: tauri::AppHandle, service_key: String) -> Result<String, String> {
    let Some(index) = SERVICES.iter().position(|(name, _, _)| *name == service_key) else {
        return Err("本机服务编号无效".to_string());
    };
    let mut state = service_state().lock().await;
    if state.processes.len() != SERVICES.len() || check_children(&mut state.processes).is_err() {
        stop_local_children(&mut state.processes).await;
        return Err("本机服务管理状态无效，请先重新启动全部服务".to_string());
    }
    let mut old_child = state.processes.remove(index);
    let _ = old_child.kill().await;
    let _ = old_child.wait().await;

    let resource_root = app
        .path()
        .resource_dir()
        .map_err(|_| "无法定位应用安装目录".to_string())?;
    let data_root = service_data_root(&app)?;
    let child = match spawn_service(&resource_root, &data_root, index).await {
        Ok(child) => child,
        Err(error) => {
            stop_local_children(&mut state.processes).await;
            return Err(error);
        }
    };
    state.processes.insert(index, child);

    let (_, _, port) = SERVICES[index];
    let ready = tokio::time::timeout(Duration::from_secs(60), async {
        loop {
            check_children(&mut state.processes)?;
            if service_health_check(port).await {
                return check_children(&mut state.processes);
            }
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    })
    .await;
    match ready {
        Ok(Ok(())) => Ok(format!("{} 服务已重启", service_key)),
        Ok(Err(error)) => {
            stop_local_children(&mut state.processes).await;
            Err(format!("{}，已停止本轮服务进程", error))
        }
        Err(_) => {
            stop_local_children(&mut state.processes).await;
            Err(format!("{} 服务未在 60 秒内恢复，已停止本轮服务进程", service_key))
        }
    }
}

fn check_children(children: &mut [Child]) -> Result<(), String> {
    for ((name, _, _), process) in SERVICES.iter().zip(children) {
        match process.try_wait() {
            Ok(Some(status)) => return Err(format!("{} 服务启动后退出（状态：{}）", name, status)),
            Err(error) => return Err(format!("无法检查 {} 服务进程状态：{}", name, error)),
            Ok(None) => {}
        }
    }
    Ok(())
}

async fn stop_local_children(children: &mut Vec<Child>) {
    for child in children.iter_mut() {
        let _ = child.kill().await;
        let _ = child.wait().await;
    }
    children.clear();
}

pub fn stop_on_exit() {
    tauri::async_runtime::block_on(async {
        if let Some(state) = LOCAL_SERVICES.get() {
            let mut state = state.lock().await;
            stop_local_children(&mut state.processes).await;
        }
    });
}

async fn service_health_check(port: u16) -> bool {
    let request = b"GET /health HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
    let response = async {
        let mut stream = TcpStream::connect(("127.0.0.1", port)).await.ok()?;
        stream.write_all(request).await.ok()?;
        let mut bytes = Vec::new();
        stream.take(65_536).read_to_end(&mut bytes).await.ok()?;
        Some(bytes)
    };
    let Some(response) = tokio::time::timeout(Duration::from_secs(3), response)
        .await
        .ok()
        .flatten()
    else {
        return false;
    };
    let response = String::from_utf8_lossy(&response);
    let Some((headers, body)) = response.split_once("\r\n\r\n") else {
        return false;
    };
    if !headers.lines().next().is_some_and(|line| line.contains(" 200 ")) {
        return false;
    }
    let Ok(value) = serde_json::from_str::<serde_json::Value>(body) else {
        return false;
    };
    let Some(data) = value.get("data") else {
        return false;
    };
    value.get("success").and_then(serde_json::Value::as_bool) == Some(true)
        && data.get("database").and_then(serde_json::Value::as_str) == Some("connected")
}

#[tauri::command]
pub async fn local_services_running() -> bool {
    let mut state = service_state().lock().await;
    let all_running = state.processes.len() == SERVICES.len()
        && check_children(&mut state.processes).is_ok();
    if !all_running {
        stop_local_children(&mut state.processes).await;
    }
    all_running
}


