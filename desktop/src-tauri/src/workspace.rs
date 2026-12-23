use crate::ImportGate;
use std::sync::Mutex;
use tauri::{Manager, WebviewWindow};

#[cfg(windows)]
pub fn disable_autofill(webview: tauri::webview::PlatformWebview) -> windows::core::Result<()> {
    use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2Settings4;
    use windows::core::Interface;

    // The controller is owned by the current WebView2 UI thread for this callback.
    unsafe {
        let settings: ICoreWebView2Settings4 = webview.controller().CoreWebView2()?.Settings()?.cast()?;
        settings.SetIsGeneralAutofillEnabled(false)?;
        settings.SetIsPasswordAutosaveEnabled(false)
    }
}

#[derive(serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct Page {
    page_number: u32,
    text: String,
}

#[derive(serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct Material {
    original_name: String,
    version_number: u32,
    pages: Vec<Page>,
}

#[derive(Default)]
pub struct Comparison {
    pending: Mutex<Option<Material>>,
}

pub fn require_main(window: &WebviewWindow) -> Result<(), String> {
    if window.label() != "main" {
        return Err("只能由主窗口操作".into());
    }
    Ok(())
}

#[tauri::command]
pub async fn show_comparison(window: WebviewWindow, material: Material) -> Result<(), String> {
    require_main(&window)?;
    if window.get_webview_window("comparison").is_some() {
        return Err("请先关闭上一个对照窗口".into());
    }
    let state = window.state::<Comparison>();
    {
        let mut pending = state.pending.lock().unwrap();
        if pending.is_some() {
            return Err("正在打开对照窗口".into());
        }
        *pending = Some(material);
    }
    let result = tauri::WebviewWindowBuilder::new(
        window.app_handle(), "comparison", tauri::WebviewUrl::App("index.html".into()),
    )
    .title("材料对照")
    .inner_size(670.0, 760.0)
    .content_protected(true)
    .build();
    if result.is_err() {
        state.pending.lock().unwrap().take();
        return Err("无法打开对照窗口".into());
    }
    Ok(())
}

#[tauri::command]
pub fn take_comparison(window: WebviewWindow) -> Option<Material> {
    if window.label() != "comparison" || window.get_webview_window("main").is_none() {
        return None;
    }
    window.state::<Comparison>().pending.lock().unwrap().take()
}

fn clear(app: &tauri::AppHandle) {
    app.state::<ImportGate>().clear();
    app.state::<Comparison>().pending.lock().unwrap().take();
    if let Some(child) = app.get_webview_window("comparison") {
        let _ = child.destroy();
    }
}

#[tauri::command]
pub fn close_comparison(window: WebviewWindow) -> Result<(), String> {
    require_main(&window)?;
    clear(window.app_handle());
    Ok(())
}

pub fn destroyed(window: &tauri::Window) {
    match window.label() {
        "main" => clear(window.app_handle()),
        "comparison" => {
            window.state::<Comparison>().pending.lock().unwrap().take();
        }
        _ => {}
    }
}

#[cfg(windows)]
fn toast() -> windows::core::Result<()> {
    use windows::core::HSTRING;
    use windows::Data::Xml::Dom::XmlDocument;
    use windows::UI::Notifications::{ToastNotification, ToastNotificationManager};
    let xml = XmlDocument::new()?;
    xml.LoadXml(&HSTRING::from(
        r#"<toast><visual><binding template="ToastGeneric"><text>律所办案</text><text>工作台有更新，请打开应用查看。</text></binding></visual></toast>"#,
    ))?;
    let notifier = ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from("com.lawfirm.caseagent"))?;
    notifier.Show(&ToastNotification::CreateToastNotification(&xml)?)
}

// There is deliberately no caller-supplied title or body.
#[tauri::command]
pub fn notify_desk(window: WebviewWindow) -> Result<(), String> {
    require_main(&window)?;
    #[cfg(windows)]
    if toast().is_ok() {
        return Ok(());
    }
    window.request_user_attention(Some(tauri::UserAttentionType::Informational))
        .map_err(|_| "无法发出系统提醒".into())
}

#[cfg(test)]
mod tests {
    use super::Material;

    #[test]
    fn comparison_rejects_extra_session_fields() {
        let payload = r#"{"original_name":"x","version_number":1,"pages":[],"token":"unexpected"}"#;
        assert!(serde_json::from_str::<Material>(payload).is_err());
    }
}
