use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub const MAX_IMPORT_BYTES: u64 = 20 * 1024 * 1024;

#[derive(Clone, serde::Serialize)]
pub struct ImportFile {
    pub name: String,
    pub bytes_base64: String,
}

pub struct ImportGate {
    allowed: Mutex<Option<PathBuf>>,
}

impl Default for ImportGate {
    fn default() -> Self {
        Self {
            allowed: Mutex::new(None),
        }
    }
}

impl ImportGate {
    pub fn authorize(&self, path: &Path) -> Result<PathBuf, String> {
        let canonical = checked_file(path, MAX_IMPORT_BYTES)?;
        *self.allowed.lock().expect("import gate") = Some(canonical.clone());
        Ok(canonical)
    }

    pub fn clear(&self) {
        self.allowed.lock().expect("import gate").take();
    }

    pub fn read(&self, path: &Path) -> Result<ImportFile, String> {
        let canonical = checked_file(path, MAX_IMPORT_BYTES)?;
        if self.allowed.lock().expect("import gate").take().as_ref() != Some(&canonical) {
            return Err("只能读取刚刚拖入或选择的文件".into());
        }
        let bytes = fs::read(&canonical).map_err(|_| "找不到这个文件".to_string())?;
        let name = canonical
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("material")
            .to_string();
        Ok(ImportFile {
            name,
            bytes_base64: encode_base64(&bytes),
        })
    }
}

fn checked_file(path: &Path, max_bytes: u64) -> Result<PathBuf, String> {
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if extension != "pdf" && extension != "txt" {
        return Err("目前只接收 PDF 或纯文本".into());
    }
    let metadata = fs::metadata(path).map_err(|_| "找不到这个文件".to_string())?;
    if !metadata.is_file() {
        return Err("找不到这个文件".into());
    }
    if metadata.len() == 0 {
        return Err("文件是空的".into());
    }
    if metadata.len() > max_bytes {
        return Err("文件超过可接收的大小".into());
    }
    path.canonicalize().map_err(|_| "找不到这个文件".to_string())
}

fn encode_base64(data: &[u8]) -> String {
    const TABLE: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let first = chunk[0];
        let second = if chunk.len() > 1 { chunk[1] } else { 0 };
        let third = if chunk.len() > 2 { chunk[2] } else { 0 };
        let value = ((first as u32) << 16) | ((second as u32) << 8) | third as u32;
        out.push(TABLE[((value >> 18) & 63) as usize] as char);
        out.push(TABLE[((value >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 { TABLE[((value >> 6) & 63) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { TABLE[(value & 63) as usize] as char } else { '=' });
    }
    out
}

#[cfg(test)]
mod tests {
    use super::{ImportGate, checked_file, encode_base64};
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn encodes_short_text() {
        assert_eq!(encode_base64(b"hi"), "aGk=");
        assert_eq!(encode_base64(b"h"), "aA==");
    }

    #[test]
    fn reads_only_a_file_that_was_just_authorized() {
        let stamp = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let allowed_path = std::env::temp_dir().join(format!("law-import-{stamp}.txt"));
        let other_path = std::env::temp_dir().join(format!("law-import-other-{stamp}.txt"));
        let rejected_path = std::env::temp_dir().join(format!("law-import-{stamp}.doc"));
        fs::write(&allowed_path, "已收到").unwrap();
        fs::write(&other_path, "另一份").unwrap();
        fs::write(&rejected_path, "doc").unwrap();
        let gate = ImportGate::default();
        assert!(gate.read(&other_path).is_err());
        gate.authorize(&allowed_path).unwrap();
        let file = gate.read(&allowed_path).unwrap();
        assert!(gate.read(&allowed_path).is_err());
        gate.authorize(&allowed_path).unwrap();
        gate.clear();
        assert!(gate.read(&allowed_path).is_err());
        assert!(file.name.ends_with(".txt"));
        assert_eq!(file.bytes_base64, encode_base64("已收到".as_bytes()));
        assert!(checked_file(&rejected_path, 20).is_err());
        let _ = fs::remove_file(allowed_path);
        let _ = fs::remove_file(other_path);
        let _ = fs::remove_file(rejected_path);
    }
}
