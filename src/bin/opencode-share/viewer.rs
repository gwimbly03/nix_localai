use super::*;
use local_ai::{body, header, send};
use std::{process::Child, sync::Mutex};
use subtle::ConstantTimeEq;
use tiny_http::{Method, Request, Server};
fn esc(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}
fn page(title: &str, content: String, live: bool, public: bool) -> String {
    let title = esc(title);
    let refresh = if live {
        r#"<meta http-equiv="refresh" content="12">"#
    } else {
        ""
    };
    let kicker = if public {
        "OpenCode · Read-only excerpt"
    } else {
        "OpenCode · Private controls"
    };
    let css = include_str!("share.css");
    format!(
        r#"<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{refresh}<title>{title}</title><style>{css}</style><main><b>{kicker}</b><h1>{title}</h1>{content}</main></html>"#
    )
}
pub fn render(item: &Value, rows: &Rows) -> String {
    let live = item["sid"].is_string();
    let label = if live {
        "Live · Refreshes every 12 seconds"
    } else {
        "Snapshot"
    };
    let mut cards = rows
        .values()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect::<Vec<_>>();
    let mut jump = "";
    if let Some(last) = cards
        .iter_mut()
        .rev()
        .find(|r| r.starts_with("<article class=\"answer\""))
    {
        *last = last.replacen("<article ", "<article id=\"latest\" ", 1);
        jump = r##"<a href="#latest">Jump to the latest reply ↓</a>"##;
    }
    page(
        item["title"].as_str().unwrap_or("Shared conversation"),
        format!(
            "<header><small>{label} · Link expires {}</small><p>AI-generated answers may contain mistakes. Check important details.</p>{jump}</header>{}<aside>End of excerpt · Tool logs and progress updates omitted.</aside>",
            stamp(item),
            cards.concat()
        ),
        live,
        true,
    )
}
fn status(args: &[&str]) -> Result<Value> {
    Ok(serde_json::from_slice(&run(args, "5")?)?)
}
pub fn prefix() -> Result<String> {
    let status = status(&["tailscale", "status", "--json"])?;
    let host = field(&status["Self"], "DNSName")?.trim_end_matches('.');
    ensure!(Regex::new(r"^[a-z0-9.-]+\.ts\.net$")?.is_match(host));
    Ok(format!("https://{host}:10000"))
}
struct Tunnel {
    target: String,
    child: Option<Child>,
    url: String,
}
fn occupied(e: &Value) -> bool {
    e["TCP"].get("10000").is_some()
        || e["Web"]
            .as_object()
            .is_some_and(|m| m.keys().any(|k| k.ends_with(":10000")))
}
fn foreground(s: &Value) -> impl Iterator<Item = &Value> {
    s["Foreground"]
        .as_object()
        .into_iter()
        .flat_map(|m| m.values())
}
impl Tunnel {
    fn stop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    fn start(&mut self) -> Result<String> {
        if let Some(c) = self.child.as_mut()
            && c.try_wait()?.is_none()
        {
            return Ok(self.url.clone());
        }
        let current = status(&["tailscale", "serve", "status", "--json"])?;
        ensure!(
            !occupied(&current) && !foreground(&current).any(occupied),
            "Port 10000 already occupied."
        );
        self.url = prefix()?;
        let key = &self.url[8..];
        let mut child = Command::new("tailscale")
            .args(["funnel", "--https=10000", &self.target])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        for _ in 0..20 {
            sleep(Duration::from_millis(250));
            if !matches!(child.try_wait(), Ok(None)) {
                break;
            }
            let Ok(state) = status(&["tailscale", "funnel", "status", "--json"]) else {
                break;
            };
            if foreground(&state).any(|e| {
                e["AllowFunnel"][key] == true
                    && e["Web"][key]["Handlers"]["/"]["Proxy"] == self.target
            }) {
                self.child = Some(child);
                return Ok(self.url.clone());
            }
        }
        let _ = child.kill();
        let _ = child.wait();
        bail!("Funnel unavailable.")
    }
}
impl Drop for Tunnel {
    fn drop(&mut self) {
        self.stop()
    }
}
fn preview(d: &Value) -> Result<String> {
    let update = d["update"].is_string();
    let action = if update {
        "Update this link".into()
    } else {
        format!(
            "Publish for {} minutes",
            d["ttl"].as_u64().context("ttl")? / 60
        )
    };
    let checks = d["checked"].as_array().context("checks")?;
    let mut cards = String::new();
    for (i, row) in d["rows"].as_array().context("rows")?.iter().enumerate() {
        let checked = if checks.iter().any(|n| n == i) {
            "checked"
        } else {
            ""
        };
        cards += &format!(
            r#"<section><label><input type="checkbox" name="row" value="{i}" {checked}> Include</label>{}</section>"#,
            row.as_str().context("row")?
        )
    }
    let control = if d["follow"] == true || update {
        format!(
            r#"<p>Live sharing automatically publishes future prompts and final replies, which may contain private information. Leave unchecked when updating to freeze the link.</p><label style="float:none"><input type="checkbox" name="follow" value="yes" {}> Include future messages automatically</label>"#,
            if update { "" } else { "required" }
        )
    } else {
        String::new()
    };
    let notice = if update {
        "The URL and expiry stay the same."
    } else {
        "Your link becomes active after publication."
    };
    Ok(page(
        "Review before sharing",
        format!(
            r#"<aside>Private preview · expires {}</aside><p>{notice} Anyone with the link can read and copy selected messages. Automatic masking may miss secrets. Uncheck messages to omit them.</p><form method="post"><input type="hidden" name="nonce" value="{}"><label class="title">Public title (optional)<input name="title" maxlength="100" value="{}" placeholder="Shared conversation"></label>{cards}<footer>{control}<button type="submit">{action}</button></footer></form>"#,
            stamp(d),
            esc(field(d, "nonce")?),
            esc(field(d, "title")?)
        ),
        false,
        false,
    ))
}
fn review(r: &mut Request, origin: &str, tunnel: &Mutex<Tunnel>) -> Result<(u16, String)> {
    ensure!(header(r, "Host") == &origin[7..]);
    let key = r.url().strip_prefix("/review/").context("path")?.to_owned();
    ensure!(Regex::new(r"^[A-Za-z0-9_-]{43}$")?.is_match(&key));
    let path = format!("{key}.draft");
    let mut tunnel = tunnel.lock().unwrap();
    let d = read(&path)?;
    ensure!(valid(&d));
    if let Some(id) = d["update"].as_str()
        && target(id, field(&d, "session")?)?["revision"] != d["revision"]
    {
        return Ok((409, "This link has changed. Request another update.".into()));
    }
    if matches!(r.method(), Method::Get | Method::Head) {
        return Ok((200, preview(&d)?));
    }
    if r.method() != &Method::Post
        || header(r, "Origin") != origin
        || header(r, "Content-Type").split(';').next() != Some("application/x-www-form-urlencoded")
    {
        return Ok((403, "Could not verify form.".into()));
    }
    let bytes = body(r, 99999)?;
    let vals = |key: &str| {
        form_urlencoded::parse(&bytes)
            .filter_map(|(k, v)| (k == key).then(|| v.into_owned()))
            .collect::<Vec<_>>()
    };
    let live = vals("follow") == ["yes"];
    if vals("nonce") != [field(&d, "nonce")?]
        || (live && d["follow"] != true && !d["update"].is_string())
    {
        return Ok((403, "Invalid selection.".into()));
    }
    if !live && d["follow"] == true && !d["update"].is_string() {
        return Ok((400, "Confirm live sharing first.".into()));
    }
    let selected = vals("row")
        .iter()
        .map(|s| s.parse())
        .collect::<Result<Vec<usize>, _>>()?;
    if selected.is_empty() {
        return Ok((400, "Select at least one message.".into()));
    }
    let title = transcript::redact(
        &vals("title")
            .first()
            .cloned()
            .unwrap_or_default()
            .trim()
            .chars()
            .take(100)
            .collect::<String>(),
    );
    let Ok(prefix) = tunnel.start() else {
        return Ok((503, "Check Tailscale Funnel on port 10000.".into()));
    };
    if d["prefix"] != prefix {
        return Ok((409, "Tailscale address changed.".into()));
    }
    let Ok((id, item)) = publish(&d, &selected, live, &title) else {
        return Ok((
            409,
            "Link or preview changed. Request a fresh preview.".into(),
        ));
    };
    fs::remove_file(root().join(path))?;
    let link = esc(&format!("{prefix}/{}", field(&item, "token")?));
    Ok((
        200,
        page(
            if live {
                "Your live link"
            } else {
                "Your read-only link"
            },
            format!(
                r#"<p>Anyone with the link can read this, even without Tailscale.</p><p class="url"><a href="{link}">{link}</a></p><aside>Expires {}</aside><p>Revoke with <code>/unshare {id}</code>.</p>"#,
                stamp(&item)
            ),
            false,
            false,
        ),
    ))
}
fn public(r: &Request) -> Result<(u16, String)> {
    if !matches!(r.method(), Method::Get | Method::Head) {
        return Ok((405, "Unavailable".into()));
    }
    let secret = r.url().strip_prefix('/').context("path")?;
    ensure!(secret.len() == 43);
    for (_, v) in records("live")? {
        if bool::from(secret.as_bytes().ct_eq(field(&v, "token")?.as_bytes())) {
            return Ok((200, field(&v, "body")?.to_string()));
        }
    }
    bail!("Unavailable")
}
fn reply(r: Request, result: Result<(u16, String)>, private: bool) {
    let (status, data) = result.unwrap_or_else(|_| (404, "Unavailable".into()));
    let forms = if private { "'self'" } else { "'none'" };
    send(
        r,
        status,
        "text/html; charset=utf-8",
        data,
        &format!(
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action {forms}"
        ),
        private,
    )
}
pub fn serve() -> Result<()> {
    let listener = || Server::http("127.0.0.1:0").map_err(anyhow::Error::from_boxed);
    let web = listener()?;
    let private = listener()?;
    let origin = format!("http://{}", private.server_addr());
    let tunnel = std::sync::Arc::new(Mutex::new(Tunnel {
        target: format!("http://{}", web.server_addr()),
        child: None,
        url: String::new(),
    }));
    let state = tunnel.clone();
    let url = origin.clone();
    thread::spawn(move || {
        for mut r in private.incoming_requests() {
            let res = review(&mut r, &url, &state);
            reply(r, res, true)
        }
    });
    let web = std::sync::Arc::new(web);
    for _ in 0..4 {
        let web = web.clone();
        thread::spawn(move || {
            for r in web.incoming_requests() {
                let res = public(&r);
                reply(r, res, false)
            }
        });
    }
    thread::spawn(follow);
    store(
        "control",
        &json!({"version":VERSION,"pid":std::process::id(),"url":origin}),
    )?;
    loop {
        {
            let mut t = tunnel.lock().unwrap();
            if records("live")?.is_empty() {
                t.stop();
                if records("draft")?.is_empty() {
                    return Ok(());
                }
            } else {
                t.start()?;
            }
        }
        sleep(Duration::from_secs(2))
    }
}
