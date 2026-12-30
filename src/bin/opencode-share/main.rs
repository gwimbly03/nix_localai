mod transcript;
mod viewer;
use anyhow::{Context, Result, bail, ensure};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use local_ai::random;
use regex::Regex;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::OnceLock,
    thread::{self, sleep},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use transcript::{Rows, export};
static ROOT: OnceLock<PathBuf> = OnceLock::new();
const VERSION: u64 = 6;
const UNIT: &str = "opencode-share.service";
fn root() -> &'static Path {
    ROOT.get().unwrap()
}
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs_f64()
}
fn stamp(item: &Value) -> String {
    chrono::DateTime::from_timestamp(item["expires"].as_f64().unwrap_or_default() as i64, 0)
        .unwrap_or_default()
        .format("%d %b %Y · %H:%M UTC")
        .to_string()
}
fn owner(sid: &str) -> String {
    format!("{:x}", Sha256::digest(sid.as_bytes()))
}
fn token() -> String {
    URL_SAFE_NO_PAD.encode(random::<32>())
}
fn hex<const N: usize>() -> String {
    random::<N>().iter().map(|n| format!("{n:02x}")).collect()
}
fn field<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str().context("Invalid share record")
}
fn run(args: &[&str], timeout: &str) -> Result<Vec<u8>> {
    let out = Command::new(env!("TIMEOUT_BIN"))
        .args(["-k", "2", timeout])
        .args(args)
        .stderr(Stdio::null())
        .output()?;
    ensure!(out.status.success(), "{} failed", args[0]);
    Ok(out.stdout)
}
fn read(name: &str) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(root().join(name))?)?)
}
fn store(name: &str, item: &Value) -> Result<()> {
    let mut tmp = tempfile::NamedTempFile::new_in(root())?;
    serde_json::to_writer(&mut tmp, item)?;
    tmp.persist(root().join(name))?;
    Ok(())
}
fn lock() -> Result<fs::File> {
    let f = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(root().join("writes.lock"))?;
    f.lock()?;
    Ok(f)
}
fn valid(v: &Value) -> bool {
    v["expires"].as_f64().is_some_and(|t| t > now())
}
fn records(kind: &str) -> Result<Vec<(String, Value)>> {
    let mut list = vec![];
    for entry in fs::read_dir(root())? {
        let name = entry?.file_name();
        let name = name.to_string_lossy();
        if let Some(id) = name.strip_suffix(&format!(".{kind}"))
            && let Ok(item) = read(&name)
        {
            if valid(&item) {
                list.push((id.to_owned(), item))
            } else {
                let _ = fs::remove_file(root().join(name.as_ref()));
            }
        }
    }
    list.sort_by(|a, b| {
        a.1["expires"]
            .as_f64()
            .partial_cmp(&b.1["expires"].as_f64())
            .unwrap()
    });
    Ok(list)
}
fn target(id: &str, session: &str) -> Result<Value> {
    ensure!(
        Regex::new("^[a-f0-9]{12}$")?.is_match(id),
        "Expected a 12-character share ID."
    );
    let v = read(&format!("{id}.live"))?;
    ensure!(
        v["session"] == session && valid(&v),
        "No active link in this conversation."
    );
    Ok(v)
}
fn duration(s: &str) -> Result<u64> {
    let cap = Regex::new("^([1-9][0-9]{0,3})(m|h)$")?
        .captures(s)
        .context("Use 1m to 1440m or 1h to 24h.")?;
    let secs = cap[1].parse::<u64>()? * if &cap[2] == "m" { 60 } else { 3600 };
    ensure!(secs <= 86400, "Maximum 24h");
    Ok(secs)
}
fn visible(old: &Value, rows: &Rows) -> Option<Rows> {
    let boundary = old["baseline"].as_array()?;
    if !rows
        .keys()
        .take(boundary.len())
        .eq(boundary.iter().map(|s| s.as_str().unwrap_or("")))
    {
        return None;
    }
    let mut visible = old["initial"].as_object()?.clone();
    for (k, v) in rows.iter().skip(boundary.len()) {
        visible.insert(k.clone(), v.clone());
    }
    Some(visible)
}
fn refresh(id: &str, old: &Value, rows: &Rows) -> Result<()> {
    let Some(visible) = visible(old, rows) else {
        return Ok(());
    };
    let body = viewer::render(old, &visible);
    if old["body"] == body {
        return Ok(());
    }
    let _guard = lock()?;
    let mut current = target(id, field(old, "session")?)?;
    if current["revision"] == old["revision"] {
        current["body"] = json!(body);
        current["included"] = json!(visible.keys().collect::<Vec<_>>());
        store(&format!("{id}.live"), &current)?
    }
    Ok(())
}
fn follow() {
    loop {
        let mut cache = std::collections::HashMap::new();
        for (id, v) in records("live").unwrap_or_default() {
            if let Some(sid) = v["sid"].as_str()
                && owner(sid) == v["session"]
                && let Ok(rows) = cache.entry(sid.to_string()).or_insert_with(|| export(sid))
            {
                let _ = refresh(&id, &v, rows);
            }
        }
        sleep(Duration::from_secs(10))
    }
}
fn publish(d: &Value, selected: &[usize], live: bool, title: &str) -> Result<(String, Value)> {
    let ids = d["ids"].as_array().context("ids")?;
    let mut rows = Rows::new();
    for (i, key) in ids.iter().enumerate() {
        if selected.contains(&i) {
            rows.insert(
                key.as_str().context("id")?.to_string(),
                d["rows"][i].clone(),
            );
        }
    }
    ensure!(!rows.is_empty(), "Select a message.");
    let baseline = if live {
        let all = export(field(d, "sid")?)?;
        ensure!(
            ids.iter()
                .all(|id| id.as_str().is_some_and(|key| all.contains_key(key)))
        );
        Some(all.keys().cloned().collect::<Vec<_>>())
    } else {
        None
    };
    let _guard = lock()?;
    ensure!(valid(d));
    let (id, expires, secret) = if let Some(id) = d["update"].as_str() {
        let old = target(id, field(d, "session")?)?;
        ensure!(old["revision"] == d["revision"]);
        (id.to_string(), old["expires"].clone(), old["token"].clone())
    } else {
        (
            hex::<6>(),
            json!(now() + d["ttl"].as_f64().context("ttl")?),
            d["reserved"].clone(),
        )
    };
    let mut item = json!({"session":d["session"],"token":secret,"expires":expires,"title":if title.is_empty(){"Shared conversation"}else{title},"revision":hex::<12>(),"included":rows.keys().collect::<Vec<_>>()});
    if let Some(b) = baseline {
        item["sid"] = d["sid"].clone();
        item["baseline"] = json!(b);
        item["initial"] = json!(rows)
    }
    item["body"] = json!(viewer::render(&item, &rows));
    store(&format!("{id}.live"), &item)?;
    Ok((id, item))
}
fn ensure_service() -> Result<String> {
    if let Ok(ctl) = read("control")
        && ctl["version"] != VERSION
    {
        let _ = Command::new("systemctl")
            .args(["--user", "stop", UNIT])
            .status();
        let _ = fs::remove_file(root().join("control"));
    }
    for i in 0..40 {
        if i % 20 == 0 {
            Command::new("systemd-run")
                .args([
                    "--user",
                    "--collect",
                    "--quiet",
                    "--unit",
                    UNIT,
                    "--property=UMask=0077",
                    "--property=NoNewPrivileges=yes",
                    "--property=KillMode=control-group",
                    "--working-directory",
                ])
                .arg(root())
                .arg(env::var("SHARE_BIN")?)
                .arg("serve")
                .stderr(Stdio::null())
                .status()?;
        }
        if let Ok(ctl) = read("control")
            && ctl["version"] == VERSION
            && let Ok(url) = field(&ctl, "url")
            && let Some(port) = url
                .strip_prefix("http://127.0.0.1:")
                .and_then(|s| s.parse::<u16>().ok())
            && std::net::TcpStream::connect((std::net::Ipv4Addr::LOCALHOST, port)).is_ok()
        {
            return Ok(url.to_string());
        }
        sleep(Duration::from_millis(100))
    }
    bail!("Cannot start the viewer. Check journalctl --user -u opencode-share.")
}
fn direct(key: &str, d: &Value) -> Result<()> {
    let url = ensure_service()?;
    let mut form = form_urlencoded::Serializer::new(String::new());
    form.append_pair("nonce", field(d, "nonce")?);
    for n in d["checked"].as_array().context("rows")? {
        form.append_pair("row", &n.to_string());
    }
    if d["follow"] == true {
        form.append_pair("follow", "yes");
    }
    let response = local_ai::client(60)
        .post(format!("{url}/review/{key}"))
        .header("Origin", &url)
        .header("Content-Type", "application/x-www-form-urlencoded")
        .send(form.finish())
        .context("Share failed. Check /shares and Tailscale Funnel.")?;
    ensure!(response.status() == 200);
    for (id, item) in records("live")? {
        if item["session"] == d["session"] && item["token"] == d["reserved"] {
            let mode = if item["sid"].is_string() {
                "live, includes future prompts and replies"
            } else {
                "snapshot"
            };
            println!(
                "Public read-only link ({mode})\n{}/{}\nExpires {} · Revoke with /unshare {id}",
                field(d, "prefix")?,
                field(&item, "token")?,
                stamp(&item)
            );
            return Ok(());
        }
    }
    bail!("Could not verify the new link. Check /shares.")
}
fn main() -> Result<()> {
    let dir = PathBuf::from(env::var("XDG_RUNTIME_DIR")?).join("opencode-share");
    if !dir.exists() {
        fs::DirBuilder::new().mode(0o700).create(&dir)?
    }
    let meta = dir.symlink_metadata()?;
    // getuid has no preconditions.
    ensure!(
        meta.is_dir() && meta.mode() & 0o077 == 0 && meta.uid() == unsafe { libc::getuid() },
        "Unsafe runtime directory"
    );
    ROOT.set(dir).unwrap();
    let args = env::args().skip(1).collect::<Vec<_>>();
    let mut args = args.iter().map(String::as_str).collect::<Vec<_>>();
    if args.starts_with(&["share", "preview"]) {
        args.remove(0);
    }
    let sid = env::var("OPENCODE_SESSION_ID").unwrap_or_default();
    let session = owner(&sid);
    let mut previous = Value::Null;
    let (mut options, mut update) = (&[][..], None);
    match args.as_slice() {
        ["serve"] => return viewer::serve(),
        ["list"] => {
            let list = records("live")?;
            if list.is_empty() {
                println!("No active shares.")
            }
            for (id, v) in list {
                println!(
                    "{id} {} expires {}",
                    if v["sid"].is_string() {
                        "live"
                    } else {
                        "snapshot"
                    },
                    stamp(&v)
                );
                if !sid.is_empty() && v["session"] == session {
                    println!("{}/{}", viewer::prefix()?, field(&v, "token")?)
                }
            }
            return Ok(());
        }
        ["revoke", ..] if args.len() <= 2 => {
            let _guard = lock()?;
            let mut n = 0;
            for (id, v) in records("live")? {
                if args
                    .get(1)
                    .map_or(!sid.is_empty() && v["session"] == session, |x| *x == id)
                {
                    fs::remove_file(root().join(format!("{id}.live")))?;
                    n += 1
                }
            }
            println!("Revoked {n} link(s).");
            return Ok(());
        }
        ["update", id] => {
            previous = target(id, &session)?;
            update = Some(*id)
        }
        ["share" | "preview", "list"] => {
            bail!("Use /shares to list active links. Nothing was published.")
        }
        ["share" | "preview", rest @ ..] => options = rest,
        _ => bail!("Use share [preview] [live] [duration], list, revoke [id] or update id."),
    }
    let live = options.first() == Some(&"live");
    if live {
        options = &options[1..]
    }
    ensure!(options.len() <= 1);
    let ttl = duration(options.first().unwrap_or(&"24h"))?;
    let rows = export(&sid)?;
    let prefix = viewer::prefix()?;
    let reserved = previous["token"]
        .as_str()
        .map(str::to_string)
        .unwrap_or_else(token);
    let checked = rows
        .keys()
        .enumerate()
        .filter_map(|(i, k)| {
            (update.is_none()
                || previous["included"]
                    .as_array()
                    .is_some_and(|a| a.iter().any(|v| v == k)))
            .then_some(i)
        })
        .collect::<Vec<_>>();
    let key = token();
    let d = json!({"rows":rows.values().collect::<Vec<_>>(),"reserved":reserved,"prefix":prefix,"title":previous["title"].as_str().unwrap_or(""),"ids":rows.keys().collect::<Vec<_>>(),"checked":checked,"update":update,"revision":previous["revision"],"follow":live,"sid":sid,"ttl":ttl,"session":session,"nonce":token(),"expires":now()+600.});
    let file = format!("{key}.draft");
    store(&file, &d)?;
    if args[0] == "share" {
        let result = direct(&key, &d);
        let _ = fs::remove_file(root().join(file));
        return result;
    }
    println!(
        "Private preview on this PC (10 minutes)\n{}/review/{key}\nTailscale link (changes require approval)\n{prefix}/{reserved}",
        ensure_service()?
    );
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn limits() {
        assert_eq!(duration("1m").unwrap(), 60);
        assert_eq!(duration("24h").unwrap(), 86400);
        for bad in ["0m", "25h", "1d", "-1h", "1h;ls"] {
            assert!(duration(bad).is_err())
        }
    }
    #[test]
    fn history() {
        let old = json!({"initial":{"a":"visible"},"baseline":["a","b"]});
        let rows = json!({"a":"changed","b":"hidden","c":"new"});
        assert_eq!(
            Value::Object(visible(&old, rows.as_object().unwrap()).unwrap()),
            json!({"a":"visible","c":"new"})
        );
        assert!(visible(&old, json!({"b":"rewound"}).as_object().unwrap()).is_none());
    }
    #[test]
    fn revisions() {
        let tmp = tempfile::tempdir().unwrap();
        ROOT.set(tmp.path().into()).unwrap();
        let d = json!({"session":"owner","reserved":token(),"ttl":60,"ids":["a","b"],"rows":["first","second"],"expires":now()+60.});
        let (id, v) = publish(&d, &[0], false, "<topic>").unwrap();
        let body = field(&v, "body").unwrap();
        assert!(
            body.contains("&lt;topic&gt;") && body.contains("first") && !body.contains("second")
        );
        assert!(target(&id, "other").is_err());
        let mut d = d;
        d["update"] = json!(id);
        d["revision"] = v["revision"].clone();
        let (_, next) = publish(&d, &[1], false, "").unwrap();
        assert_eq!(v["token"], next["token"]);
        assert_eq!(v["expires"], next["expires"]);
        assert!(publish(&d, &[0], false, "").is_err());
        let mut expired = next;
        expired["expires"] = json!(0);
        store(&format!("{id}.live"), &expired).unwrap();
        assert!(records("live").unwrap().is_empty());
    }
}
