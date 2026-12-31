use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::PathBuf,
    process::Command,
};
type Files = BTreeMap<String, String>;
fn cached(repo: &str) -> Result<Files> {
    let root =
        PathBuf::from("/var/cache/llama-cpp").join(format!("models--{}", repo.replace('/', "--")));
    let rev = fs::read_to_string(root.join("refs/main"))?;
    ensure!(rev.trim().len() == 40 && rev.trim().bytes().all(|b| b.is_ascii_hexdigit()));
    let mut files = Files::new();
    let snapshot = root.join("snapshots").join(rev.trim());
    let mut dirs = vec![snapshot.clone()];
    while let Some(dir) = dirs.pop() {
        for entry in fs::read_dir(dir)? {
            let e = entry?;
            if e.file_type()?.is_dir() {
                dirs.push(e.path());
                continue;
            }
            let file = e
                .path()
                .strip_prefix(&snapshot)?
                .to_string_lossy()
                .into_owned();
            if !file.ends_with(".gguf") {
                continue;
            }
            let blob = fs::canonicalize(e.path())?;
            ensure!(
                blob.parent() == Some(root.join("blobs").as_path()),
                "unexpected cache layout"
            );
            let hash = blob
                .file_name()
                .context("cache filename")?
                .to_string_lossy();
            ensure!(hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()));
            files.insert(file, hash.into_owned());
        }
    }
    ensure!(!files.is_empty(), "no cached weights");
    Ok(files)
}
fn changes(local: &Files, remote: &Value) -> Result<Files> {
    let files = remote["siblings"].as_array().context("missing file list")?;
    ensure!(!files.is_empty());
    let mut delta = Files::new();
    for (name, hash) in local {
        let Some(file) = files.iter().find(|x| x["rfilename"] == *name) else {
            delta.insert(name.clone(), "removed or renamed".into());
            continue;
        };
        let new = file["lfs"]["sha256"].as_str().context("missing SHA256")?;
        if new != hash {
            delta.insert(name.clone(), new.to_owned());
        }
    }
    Ok(delta)
}
fn main() -> Result<()> {
    let notify = env::args().any(|s| s == "--notify");
    let home = PathBuf::from(env::var("HOME")?);
    let config = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".config"));
    let ini = fs::read_to_string(config.join("llama.cpp/models.ini"))?;
    let state = env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".local/state"))
        .join("local-ai");
    let mut sources = BTreeMap::<String, Files>::new();
    let pins: Value = serde_json::from_str(include_str!("../image-models.json"))?;
    for pin in pins.as_object().unwrap().values() {
        sources
            .entry(pin["repo"].as_str().unwrap().into())
            .or_default()
            .insert(
                pin["file"].as_str().unwrap().into(),
                pin["sha256"].as_str().unwrap().into(),
            );
    }
    let repos = ini
        .lines()
        .filter_map(|line| line.split_once('='))
        .filter(|(k, _)| k.trim() == "hf-repo")
        .map(|(_, v)| v.trim().split(':').next().unwrap())
        .collect::<BTreeSet<_>>();
    let valid = regex::Regex::new(r"^[\w-][\w.-]*/[\w-][\w.-]*$")?;
    for repo in repos {
        if !valid.is_match(repo) {
            continue;
        }
        match cached(repo) {
            Ok(files) => {
                sources.insert(repo.to_owned(), files);
            }
            Err(_) => eprintln!("{repo}: no comparable local cache, skipped"),
        }
    }
    let agent = local_ai::client(25);
    let mut failed = false;
    for (repo, files) in sources {
        let check = || -> Result<()> {
            let data: Value = agent
                .get(format!(
                    "https://huggingface.co/api/models/{repo}?blobs=true"
                ))
                .call()?
                .body_mut()
                .with_config()
                .limit(8_000_000)
                .read_json()?;
            let delta = changes(&files, &data)?;
            let record = state.join(repo.replace('/', "--"));
            if delta.is_empty() {
                println!("{repo}: current");
                if notify && record.exists() {
                    fs::remove_file(record)?
                }
                return Ok(());
            }
            println!("{repo}: review https://huggingface.co/{repo}/tree/main");
            for (name, change) in &delta {
                println!(
                    "  {name} ({})",
                    if change.len() == 64 {
                        "updated"
                    } else {
                        change
                    }
                )
            }
            let key = serde_json::to_string(&delta)?;
            if notify && fs::read_to_string(&record).ok().as_ref() != Some(&key) {
                ensure!(
                    Command::new("notify-send")
                        .args([
                            "--app-name=Local AI",
                            "Model files changed",
                            &format!("{repo}\nRun ai-model-updates for details.")
                        ])
                        .status()?
                        .success(),
                    "desktop notification failed"
                );
                fs::create_dir_all(&state)?;
                fs::write(record, key)?;
            }
            Ok(())
        };
        if let Err(e) = check() {
            failed = true;
            eprintln!("{repo}: check failed ({e})")
        }
    }
    ensure!(!failed, "One or more update checks failed");
    Ok(())
}
#[test]
fn compares_only_tracked_weights() {
    let local = Files::from([("a.gguf".into(), "old".into())]);
    let mut remote = serde_json::json!({"siblings":[{"rfilename":"README.md"},{"rfilename":"a.gguf","lfs":{"sha256":"old"}}]});
    assert!(changes(&local, &remote).unwrap().is_empty());
    remote["siblings"][1]["lfs"]["sha256"] = Value::from("new");
    assert_eq!(changes(&local, &remote).unwrap()["a.gguf"], "new");
    remote["siblings"][1]["rfilename"] = Value::from("b.gguf");
    assert_eq!(
        changes(&local, &remote).unwrap()["a.gguf"],
        "removed or renamed"
    );
    assert!(changes(&local, &Value::Null).is_err());
}
