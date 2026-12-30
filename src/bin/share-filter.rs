// Discard tool payloads while decoding. Keep turn boundaries for the viewer's
// transcript policy, which still handles redaction and safe Markdown.
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use std::io;

#[derive(Deserialize, Serialize)]
struct Export {
    info: Info,
    messages: Vec<Message>,
}
#[derive(Deserialize, Serialize)]
struct Info {
    id: String,
}
#[derive(Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Message {
    User {
        id: String,
        text: String,
    },
    Assistant {
        id: String,
        finish: Option<String>,
        agent: Option<String>,
        #[serde(default)]
        content: Vec<Part>,
    },
    Synthetic {
        metadata: Option<Metadata>,
    },
    Idle,
    Compaction,
    #[serde(other)]
    Other,
}
#[derive(Deserialize, Serialize)]
struct Metadata {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    instruction: Option<serde_json::Value>,
}
#[derive(Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Part {
    Text {
        text: String,
    },
    #[serde(other)]
    Other,
}

fn filter(bytes: &[u8], sid: &str) -> Result<Vec<Message>> {
    let export: Export = serde_json::from_slice(bytes)?;
    ensure!(export.info.id == sid, "Unexpected session");
    Ok(export.messages)
}
fn main() -> Result<()> {
    let sid = std::env::args()
        .nth(1)
        .ok_or_else(|| anyhow::anyhow!("Missing session ID"))?;
    let data = io::read_to_string(io::stdin())?;
    serde_json::to_writer(io::stdout().lock(), &filter(data.as_bytes(), &sid)?)?;
    Ok(())
}
#[test]
fn drop_private_parts() {
    let data=br#"{"info":{"id":"x"},"messages":[{"type":"user","id":"1","text":"question"},{"type":"tool","text":"private"},{"type":"assistant","id":"2","finish":"stop","content":[{"type":"reasoning","text":"private"},{"type":"text","text":"answer"}]}]}"#;
    assert!(filter(data, "y").is_err());
    let out = serde_json::to_string(&filter(data, "x").unwrap()).unwrap();
    assert!(out.contains("answer") && !out.contains("private"));
}
