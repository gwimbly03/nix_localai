// Discard tool payloads while decoding. Keep turn boundaries for the viewer's
// transcript policy, which still handles redaction and safe Markdown.
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};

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
        #[serde(default)]
        id: String,
        text: String,
    },
    Assistant {
        #[serde(default)]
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
#[test]
fn drop_private_parts() {
    let data=br#"{"info":{"id":"x"},"messages":[{"type":"user","id":"1","text":"question"},{"type":"tool","text":"private"},{"type":"assistant","id":"2","finish":"stop","content":[{"type":"reasoning","text":"private"},{"type":"text","text":"answer"}]}]}"#;
    assert!(filter(data, "y").is_err());
    let out = serde_json::to_string(&filter(data, "x").unwrap()).unwrap();
    assert!(out.contains("answer") && !out.contains("private"));
}
use pulldown_cmark::{Event, Options, Parser, Tag, TagEnd, html};
use regex::Regex;
use serde_json::{Map, Value};
use std::sync::LazyLock;
pub type Rows = Map<String, Value>;
pub fn redact(text: &str) -> String {
    static RULES: LazyLock<Vec<(Regex, &str)>> = LazyLock::new(|| {
        [
(r"(?is)<(?:think|reasoning)>.*?(?:</(?:think|reasoning)>|\z)",""),
(r"(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\z)","[private key removed]"),
(r"(?i)\b(?:bearer\s+|gh[pousr]_|github_pat_|sk-|AKIA|ses_|xox[baprs]-)[\w.+/=-]{8,}","[redacted]"),
(r#"(?i)\b(?:password|passwd|api[_-]?key|secret|token|authorization|cookie)["']?\s*[:=]\s*[^\n]+"#,"[redacted]"),
(r"(?i)https?://[^\s/]*(?:\.ts\.net:10000|127\.0\.0\.1:\d+|localhost:\d+)/\S+","[private link]"),
(r"(?i)https?://\S*(?:@|\?[^ \n]*(?:signature|credential|access_token|key)=)\S*","[private link]"),
(r"/(?:home|Users)/[^/\s]+","~")
].into_iter().map(|(p,r)|(Regex::new(p).unwrap(),r)).collect()
    });
    RULES.iter().fold(text.to_owned(), |s, (re, repl)| {
        re.replace_all(&s, *repl).into_owned()
    })
}
fn markdown(text: &str) -> String {
    let mut out = String::new();
    let mut blocked = false;
    let events = Parser::new_ext(text, Options::ENABLE_TABLES).filter_map(|event| match event {
        Event::Html(s) | Event::InlineHtml(s) => Some(Event::Text(s)),
        Event::Start(Tag::Image { .. }) | Event::End(TagEnd::Image) => None,
        Event::Start(Tag::Link { ref dest_url, .. }) => {
            blocked = !(dest_url.starts_with("https://") || dest_url.starts_with("http://"));
            (!blocked).then_some(event)
        }
        Event::End(TagEnd::Link) if blocked => {
            blocked = false;
            None
        }
        _ => Some(event),
    });
    html::push_html(&mut out, events);
    out
}
fn rows(bytes: &[u8], sid: &str) -> Result<Rows> {
    let skip = Regex::new(r"^(?:/(?:share|shares|unshare|update)\b|\[Local snapshot command\])")?;
    let summary = Regex::new(
        r"(?im)^\W*(?:objective|work done so far|context summary|what.s left / next steps):",
    )?;
    let mut waiting = false;
    let mut reply = false;
    let mut total = 0;
    let mut out = Rows::new();
    for msg in filter(bytes, sid)? {
        let (id, question, text) = match msg {
            Message::Synthetic {
                metadata:
                    Some(Metadata {
                        instruction: Some(_),
                    }),
            } => continue,
            Message::Synthetic { .. } | Message::Idle | Message::Compaction => {
                waiting = false;
                continue;
            }
            Message::User { id, text } => {
                waiting = !skip.is_match(text.trim());
                if !waiting {
                    continue;
                }
                (id, true, text)
            }
            Message::Assistant {
                id,
                finish,
                agent,
                content,
            } if waiting && finish.as_deref() == Some("stop") => {
                waiting = false;
                let text = content
                    .into_iter()
                    .filter_map(|p| match p {
                        Part::Text { text } => Some(text),
                        _ => None,
                    })
                    .collect::<Vec<_>>()
                    .join("\n\n");
                if matches!(agent.as_deref(), Some("compaction" | "summary" | "title"))
                    || summary.is_match(&text)
                    || text.contains("/review/")
                    || text.contains("OPENCODE_SESSION_ID")
                {
                    continue;
                }
                (id, false, text)
            }
            _ => continue,
        };
        if text.trim().is_empty() {
            continue;
        }
        ensure!(
            !id.is_empty() && !out.contains_key(&id),
            "Missing or duplicate OpenCode IDs."
        );
        let safe = redact(&text);
        total += safe.len();
        ensure!(total <= 2_000_000, "Visible transcript exceeds 2 MB.");
        let (class, label) = if question {
            ("question", "YOU")
        } else {
            reply = true;
            ("answer", "QWEN")
        };
        out.insert(
            id,
            Value::String(format!(
                r#"<article class="{class}"><b>{label}</b>{}</article>"#,
                markdown(&safe)
            )),
        );
    }
    ensure!(
        reply,
        "No completed, shareable assistant reply found in this session."
    );
    Ok(out)
}
pub fn export(sid: &str) -> Result<Rows> {
    ensure!(
        Regex::new(r"^ses_[A-Za-z0-9_-]+$")?.is_match(sid),
        "Run from the current OpenCode session."
    );
    rows(
        &super::run(&["opencode", "session", "export", sid], "30")?,
        sid,
    )
}
#[test]
fn policy() {
    let data=br#"{"info":{"id":"x"},"messages":[{"type":"user","id":"1","text":"token=hidden"},{"type":"assistant","finish":"tool-calls"},{"type":"synthetic","metadata":{"instruction":true}},{"type":"assistant","finish":"stop","id":"2","content":[{"type":"text","text":"answer <script> ![img](https://x) [x](javascript:bad) <think>hidden</think>"}]},{"type":"user","text":"/share live"},{"type":"assistant","id":"3","finish":"stop","content":[{"type":"text","text":"hidden"}]}]}"#;
    let result = rows(data, "x").unwrap();
    assert_eq!(result.len(), 2);
    let s = result["2"].as_str().unwrap();
    assert!(s.contains("answer"));
    for bad in ["hidden", "<script", "<img", "javascript:"] {
        assert!(!s.contains(bad))
    }
    assert!(!result["1"].as_str().unwrap().contains("hidden"));
}
