use anyhow::{Context, Result};
use serde_json::{Value, json};
use std::{
    fs,
    process::Command,
    thread,
    time::{Duration, Instant},
};
use tiny_http::{Header, Method, Response, Server};
fn rounded(n: f64) -> Value {
    json!((n * 10.).round() / 10.)
}
fn counters(data: &mut Value, raw: &str) {
    for line in raw.lines() {
        let Some((name, val)) = line.split_once(' ') else {
            continue;
        };
        let key = name.strip_prefix("llamacpp:").unwrap_or(name);
        if matches!(
            key,
            "predicted_tokens_seconds"
                | "prompt_tokens_seconds"
                | "requests_processing"
                | "requests_deferred"
                | "tokens_predicted_total"
        ) {
            if let Ok(n) = val.trim().parse::<f64>()
                && n.is_finite()
            {
                data[key] = rounded(n)
            }
        }
    }
}
fn inference() -> Result<Value> {
    let agent = local_ai::client(2);
    let models: Value = agent
        .get("http://127.0.0.1:5030/models")
        .call()?
        .body_mut()
        .with_config()
        .limit(2000000)
        .read_json()?;
    let Some(id) = models["data"]
        .as_array()
        .context("missing data")?
        .iter()
        .find(|m| m["status"]["value"] == "loaded")
        .and_then(|m| m["id"].as_str())
    else {
        return Ok(json!({"status":"No loaded model"}));
    };
    let mut data = json!({"status":"Loaded","model":id});
    let raw = agent
        .get("http://127.0.0.1:5030/metrics")
        .query("model", id)
        .query("autoload", "false")
        .call()
        .and_then(|mut r| r.body_mut().with_config().limit(2000000).read_to_string());
    match raw {
        Ok(s) => counters(&mut data, &s),
        Err(_) => data["status"] = json!("Loaded · counters unavailable"),
    }
    Ok(data)
}
fn cpu() -> Result<(u64, u64)> {
    let ticks = fs::read_to_string("/proc/stat")?
        .split_whitespace()
        .skip(1)
        .take(8)
        .map(str::parse)
        .collect::<Result<Vec<u64>, _>>()?;
    anyhow::ensure!(ticks.len() == 8);
    Ok((ticks.iter().sum(), ticks[3] + ticks[4]))
}
fn sample() -> Result<String> {
    let (start, idle) = cpu()?;
    let mut data = inference().unwrap_or_else(|_| json!({"status":"Router unavailable"}));
    let mem = fs::read_to_string("/proc/meminfo")?;
    let gib = |key: &str| -> Result<f64> {
        Ok(mem
            .lines()
            .find_map(|l| l.strip_prefix(key))
            .and_then(|s| s.split_whitespace().next())
            .context("memory")?
            .parse::<f64>()?
            / 1048576.)
    };
    let total = gib("MemTotal:")?;
    data["ramMax"] = rounded(total);
    data["ram"] = rounded(total - gib("MemAvailable:")?);
    if let Ok(row) = Command::new(env!("TIMEOUT_BIN"))
        .args([
            "2",
            "/run/current-system/sw/bin/nvidia-smi",
            "-i",
            "0",
            "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
            "--format=csv,noheader,nounits",
        ])
        .output()
        && row.status.success()
    {
        for (key, val) in ["gpu", "vram", "vramMax", "temp", "power"]
            .into_iter()
            .zip(String::from_utf8_lossy(&row.stdout).split(','))
        {
            if let Ok(n) = val.trim().parse::<f64>()
                && n.is_finite()
            {
                data[key] = rounded(n)
            }
        }
    }
    thread::sleep(Duration::from_millis(150));
    let (end, rest) = cpu()?;
    data["cpu"] = rounded(
        100. * (1. - rest.saturating_sub(idle) as f64 / end.saturating_sub(start).max(1) as f64),
    );
    Ok(data.to_string())
}
fn main() -> Result<()> {
    let server = Server::http("127.0.0.1:5033").map_err(anyhow::Error::from_boxed)?;
    let mut cache: Option<(Instant, String)> = None;
    for req in server.incoming_requests() {
        if req.method() != &Method::Get || req.url() != "/metrics/data" {
            let _ = req.respond(Response::empty(404));
            continue;
        }
        if cache
            .as_ref()
            .is_none_or(|(time, _)| time.elapsed() >= Duration::from_secs(2))
        {
            cache = sample().ok().map(|s| (Instant::now(), s));
        }
        if let Some((_, body)) = &cache {
            let _ = req.respond(
                Response::from_string(body.clone())
                    .with_header(Header::from_bytes("Content-Type", "application/json").unwrap())
                    .with_header(Header::from_bytes("Cache-Control", "no-store").unwrap()),
            );
        } else {
            let _ = req.respond(Response::empty(503));
        }
    }
    Ok(())
}
#[test]
fn aggregate_only() {
    let mut data = json!({});
    counters(
        &mut data,
        "llamacpp:requests_processing 2\nprivate 3\nprompt_tokens_seconds NaN",
    );
    assert_eq!(data, json!({"requests_processing":2.0}));
}
