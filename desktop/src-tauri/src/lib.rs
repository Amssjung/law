fn allows_service_url(raw: &str, debug_build: bool) -> bool {
    let value = raw.trim().trim_end_matches('/');
    if value.is_empty()
        || value.contains('@')
        || value.contains('\\')
        || value.contains('?')
        || value.contains('#')
        || value.chars().any(char::is_whitespace)
    {
        return false;
    }
    let (scheme, rest) = if let Some(rest) = value.strip_prefix("https://") {
        ("https", rest)
    } else if let Some(rest) = value.strip_prefix("http://") {
        ("http", rest)
    } else {
        return false;
    };
    if rest.is_empty() || rest.contains('/') {
        return false;
    }
    if scheme == "http" && !debug_build {
        return false;
    }
    has_host_and_optional_port(rest)
}

fn is_allowed_service_url(raw: &str) -> bool {
    allows_service_url(raw, cfg!(debug_assertions))
}

fn has_host_and_optional_port(rest: &str) -> bool {
    if let Some(rest) = rest.strip_prefix('[') {
        let Some((host, after)) = rest.split_once(']') else {
            return false;
        };
        if host.is_empty() || !host.contains(':') || !host.chars().all(|ch| ch.is_ascii_hexdigit() || ch == ':') {
            return false;
        }
        return after.is_empty() || is_port_suffix(after);
    }
    match rest.rsplit_once(':') {
        Some((host, port)) => is_host(host) && is_port(port),
        None => is_host(rest),
    }
}

fn is_host(host: &str) -> bool {
    if host.is_empty() || host.starts_with('.') || host.ends_with('.') || host.contains("..") {
        return false;
    }
    host.split('.').all(is_host_label)
}

fn is_host_label(label: &str) -> bool {
    let bytes = label.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 63
        && bytes[0].is_ascii_alphanumeric()
        && bytes[bytes.len() - 1].is_ascii_alphanumeric()
        && bytes.iter().all(|byte| byte.is_ascii_alphanumeric() || *byte == b'-')
}

fn is_port_suffix(value: &str) -> bool {
    value.strip_prefix(':').is_some_and(is_port)
}

fn is_port(value: &str) -> bool {
    if value.is_empty() || value.len() > 5 || value.starts_with('0') {
        return false;
    }
    value
        .parse::<u16>()
        .is_ok_and(|port| (1..=65535).contains(&port))
}

mod import_gate;
mod workspace;

use import_gate::{ImportFile, ImportGate};
use tauri::{Emitter, Manager, State};

fn rejection_message(raw: &str) -> String {
    if !cfg!(debug_assertions) && raw.trim().trim_end_matches('/').starts_with("http://") {
        "正式版本只接受 https 服务地址".into()
    } else if cfg!(debug_assertions) {
        "开发构建只接受不带路径、账号和参数的 http 或 https 服务根地址".into()
    } else {
        "正式版本只接受不带路径、账号和参数的 https 服务根地址".into()
    }
}

#[tauri::command]
fn allow_service_url(url: String) -> Result<String, String> {
    let normalized = url.trim().trim_end_matches('/').to_string();
    if is_allowed_service_url(&normalized) {
        Ok(normalized)
    } else {
        Err(rejection_message(&url))
    }
}

#[tauri::command]
fn pick_import_file(window: tauri::WebviewWindow, gate: State<ImportGate>) -> Result<ImportFile, String> {
    workspace::require_main(&window)?;
    let path = rfd::FileDialog::new()
        .set_title("选择 PDF 或纯文本")
        .add_filter("PDF 或纯文本", &["pdf", "txt"])
        .pick_file()
        .ok_or_else(|| "没有选择文件".to_string())?;
    gate.authorize(&path)?;
    gate.read(&path)
}

#[tauri::command]
fn read_dropped_file(window: tauri::WebviewWindow, gate: State<ImportGate>, path: String) -> Result<ImportFile, String> {
    workspace::require_main(&window)?;
    gate.read(std::path::Path::new(&path))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(ImportGate::default())
        .manage(workspace::Comparison::default())
        .setup(|_app| {
            #[cfg(windows)]
            {
                let main = _app.get_webview_window("main").ok_or("主窗口未创建")?;
                let handle = _app.handle().clone();
                main.with_webview(move |webview| {
                    if workspace::disable_autofill(webview).is_err() {
                        eprintln!("无法关闭表单保存，请更新 WebView2 运行时");
                        handle.exit(1);
                    }
                })?;
            }
            Ok(())
        })
        // The main webview is window content. Notify the UI only after the native gate runs.
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::Destroyed) {
                workspace::destroyed(window);
            }
            if window.label() != "main" {
                return;
            }
            if let tauri::WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) = event {
                if let Some(path) = paths.first() {
                    let gate = window.state::<ImportGate>();
                    let _ = gate.authorize(path);
                    let _ = window.emit_to(window.label(), "law-import-drop", path);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            allow_service_url, pick_import_file, read_dropped_file, workspace::notify_desk,
            workspace::show_comparison, workspace::take_comparison, workspace::close_comparison,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::allows_service_url;

    #[test]
    fn development_build_accepts_a_configured_http_server() {
        assert!(allows_service_url("http://127.0.0.1:8000", true));
        assert!(allows_service_url("http://localhost:8000/", true));
        assert!(allows_service_url("http://192.168.1.20:8000", true));
        assert!(allows_service_url("http://law-server.local:8000", true));
        assert!(allows_service_url("https://firm.example", true));
    }

    #[test]
    fn release_build_accepts_only_https_roots() {
        assert!(allows_service_url("https://firm.example", false));
        assert!(allows_service_url("https://firm.example:8443", false));
        assert!(!allows_service_url("http://127.0.0.1:8000", false));
        assert!(!allows_service_url("http://192.168.1.20:8000", false));
    }

    #[test]
    fn paths_accounts_and_queries_are_rejected() {
        for debug_build in [true, false] {
            assert!(!allows_service_url("https://firm.example/api", debug_build));
            assert!(!allows_service_url("https://user:secret@firm.example", debug_build));
            assert!(!allows_service_url("https://firm.example?token=1", debug_build));
            assert!(!allows_service_url("https://firm.example#session", debug_build));
            assert!(!allows_service_url("", debug_build));
        }
    }
}
