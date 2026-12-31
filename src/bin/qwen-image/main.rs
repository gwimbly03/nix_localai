use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use image::{DynamicImage, imageops::FilterType};
use local_ai::{
    body, client, header,
    media::{MAX, decode},
    random, send,
};
use serde_json::{Value, json};
use std::{
    env, fs,
    process::{Command, Stdio},
    sync::Mutex,
    thread::{self, sleep},
    time::{Duration, Instant},
};
use tiny_http::{Method, Request, Server};
mod gif;
const STEAM: &str = "/run/qwen-image/steam";
const SIGMAS: &str = "1.0,0.978453,0.95418,0.926626,0.89508,0.845148,0.704534,0.414568,0.0";
fn release() -> Result<()> {
    let agent = client(30);
    let models: Value = agent
        .get("http://127.0.0.1:5030/models")
        .call()?
        .body_mut()
        .read_json()?;
    let mut loaded = vec![];
    for model in models["data"].as_array().context("models")? {
        let state = model["status"]["value"].as_str().context("state")?;
        ensure!(state != "loading", "Chat is busy.");
        if state == "loaded" {
            let id = model["id"].as_str().context("id")?;
            let slots: Vec<Value> = agent
                .get("http://127.0.0.1:5030/slots")
                .query("model", id)
                .call()?
                .body_mut()
                .read_json()?;
            ensure!(
                slots.iter().all(|s| s["is_processing"] == false),
                "Chat is busy."
            );
            loaded.push(id)
        }
    }
    for id in loaded {
        ensure!(
            agent
                .post("http://127.0.0.1:5030/models/unload")
                .send_json(json!({"model":id}))?
                .status()
                == 200
        )
    }
    let start = Instant::now();
    loop {
        let out = Command::new(env!("TIMEOUT_BIN"))
            .args([
                "5",
                "/run/current-system/sw/bin/nvidia-smi",
                "-i",
                "0",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ])
            .output()?;
        ensure!(out.status.success(), "GPU unavailable");
        if std::str::from_utf8(&out.stdout)?.trim().parse::<u32>()? >= 12288 {
            return Ok(());
        }
        ensure!(start.elapsed().as_secs() < 10, "Under 12 GiB of VRAM free.");
        sleep(Duration::from_secs(1))
    }
}
fn reference(data: &[u8]) -> Result<DynamicImage> {
    let im = decode(data, None)?;
    let scale = 1024. / ((im.width() * im.height()) as f64).sqrt();
    let dim = |n: u32| (n as f64 * scale / 32.).round() as u32 * 32;
    Ok(im.resize_exact(dim(im.width()), dim(im.height()), FilterType::Lanczos3))
}
fn generate(
    prompt: &str,
    reference: Option<DynamicImage>,
    size: Option<(u32, u32)>,
) -> Result<Vec<u8>> {
    let steam = || fs::metadata(STEAM).and_then(|m| m.modified()).ok();
    let launch = steam();
    release()?;
    let tmp = tempfile::tempdir()?;
    fs::write(tmp.path().join("prompt.txt"), prompt)?;
    let (w, h) = size
        .or_else(|| reference.as_ref().map(|im| (im.width(), im.height())))
        .unwrap_or((1024, 1024));
    let mut cmd = Command::new(env::var("SD_CLI")?);
    cmd.current_dir(tmp.path()).stdout(Stdio::null()).args([
        "--diffusion-model",
        &env::var("DENOISER")?,
        "--llm",
        &env::var("ENCODER")?,
        "--vae",
        &env::var("VAE")?,
        "--prompt-file",
        "prompt.txt",
        "-W",
        &w.to_string(),
        "-H",
        &h.to_string(),
        "--steps",
        "8",
        "--cfg-scale",
        "1",
        "--sampling-method",
        "euler",
        "--sigmas",
        SIGMAS,
        "--offload-to-cpu",
        "--max-vram",
        "-1",
        "--vae-tiling",
        "--disable-image-metadata",
        "--flash-attn",
        "on",
        "-s",
        &(u32::from_ne_bytes(random()) >> 1).to_string(),
        "-o",
        "image.png",
    ]);
    if let Some(im) = reference {
        im.save(tmp.path().join("reference.png"))?;
        cmd.args(["--llm_vision", &env::var("VISION")?, "-r", "reference.png"]);
    }
    let mut worker = cmd.spawn()?;
    let start = Instant::now();
    loop {
        if let Some(s) = worker.try_wait()? {
            ensure!(s.success(), "Generation failed.");
            break;
        }
        let cancelled = steam().is_some_and(|t| Some(t) != launch);
        if cancelled || start.elapsed().as_secs() >= 600 {
            let _ = worker.kill();
            let _ = worker.wait();
            anyhow::bail!(if cancelled {
                "Cancelled for Steam."
            } else {
                "Generation timed out."
            })
        }
        sleep(Duration::from_millis(250))
    }
    Ok(fs::read(tmp.path().join("image.png"))?)
}
fn prompt(v: &Value) -> Result<&str> {
    let p = v["prompt"].as_str().context("prompt")?;
    ensure!(!p.trim().is_empty() && p.chars().count() <= 2000);
    Ok(p)
}
fn process(v: Value, gif: bool) -> Result<Vec<u8>> {
    if gif {
        return gif::render(&v);
    }
    let (p, wide) = styled_prompt(&v)?;
    let size = output_size(&v, wide)?;
    let im = if let Some(r) = v.get("reference") {
        Some(reference(&STANDARD.decode(r.as_str().context("image")?)?)?)
    } else {
        None
    };
    generate(&p, im, size).context("generation")
}

fn output_size(v: &Value, wide: bool) -> Result<Option<(u32, u32)>> {
    let size = match v
        .get("size")
        .unwrap_or(&json!("auto"))
        .as_str()
        .context("size")?
    {
        "auto" if wide => Some((1344, 768)),
        "auto" => None,
        s @ ("768x768" | "1024x1024" | "1280x960" | "960x1280" | "1344x768" | "768x1344"
        | "1536x1536") => {
            let (w, h) = s.split_once('x').unwrap();
            Some((w.parse()?, h.parse()?))
        }
        _ => anyhow::bail!("size"),
    };
    Ok(size)
}

fn styled_prompt(v: &Value) -> Result<(String, bool)> {
    let p = prompt(v)?;
    let Some(style) = v.get("style") else {
        return Ok((p.to_owned(), false));
    };
    let (direction, wide) = match style.as_str() {
        Some("anime") => ("Anime illustration with clean tapered linework, crisp cel shading and vibrant colors.", false),
        Some("manga") => ("Black-and-white manga illustration with expressive ink lines, patterned screentones and strong contrast.", false),
        Some("anime_wallpaper") => ("Cinematic anime wallpaper with layered scenery, atmospheric lighting and a clear focal point. Leave quiet space for desktop icons.", true),
        _ => anyhow::bail!("style"),
    };
    Ok((format!("{p}\n{direction}"), wide))
}

#[test]
fn illustration_presets() {
    for (style, keyword, wide) in [
        ("anime", "cel shading", false),
        ("manga", "screentones", false),
        ("anime_wallpaper", "desktop icons", true),
    ] {
        let (text, widescreen) = styled_prompt(&json!({"prompt":"Forest","style":style})).unwrap();
        assert!(text.starts_with("Forest\n") && text.contains(keyword));
        assert_eq!(widescreen, wide);
    }
    assert_eq!(output_size(&json!({}), true).unwrap(), Some((1344, 768)));
    assert_eq!(output_size(&json!({"size":"auto"}), false).unwrap(), None);
    assert_eq!(output_size(&json!({"size":"768x1344"}), true).unwrap(), Some((768, 1344)));
    assert_eq!(styled_prompt(&json!({"prompt":"Forest"})).unwrap(), ("Forest".into(), false));
    assert!(styled_prompt(&json!({"prompt":"Forest","style":"unknown"})).is_err());
}
const CSP: &str = "default-src 'none'; connect-src 'self'; img-src blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'";
static BUSY: Mutex<()> = Mutex::new(());
fn handle(mut r: Request) {
    let h = header(&r, "Host");
    let valid = matches!(
        h,
        "localhost:8080" | "127.0.0.1:8080" | "127.0.0.1:5031" | "localhost:5031"
    ) || (!h.is_empty() && env::var("QWEN_TAILNET_HOST").as_deref() == Ok(h));
    let origin = header(&r, "Origin");
    if valid && r.method() == &Method::Get && matches!(r.url(), "/" | "/images" | "/images/") {
        return send(
            r,
            200,
            "text/html; charset=utf-8",
            include_str!("images.html"),
            CSP,
            false,
        );
    }
    if !valid
        || r.method() != &Method::Post
        || !matches!(
            r.url(),
            "/gif" | "/images/gif" | "/generate" | "/images/generate"
        )
        || header(&r, "Content-Type") != "application/json"
        || (!origin.is_empty()
            && origin != format!("http://{h}")
            && origin != format!("https://{h}"))
    {
        return send(r, 403, "text/plain", "Request denied", CSP, false);
    }
    let Ok(_guard) = BUSY.try_lock() else {
        return send(
            r,
            409,
            "text/plain",
            "Another image is being generated.",
            CSP,
            false,
        );
    };
    let gif = r.url().ends_with("/gif");
    match body(&mut r, 4 * MAX.div_ceil(3) + 65536)
        .and_then(|b| process(serde_json::from_slice(&b)?, gif))
    {
        Ok(bytes) => send(
            r,
            200,
            if gif { "image/gif" } else { "image/png" },
            bytes,
            CSP,
            false,
        ),
        Err(e) if e.to_string() == "generation" => send(
            r,
            503,
            "text/plain",
            match e.root_cause().to_string().as_str() {
                "Chat is busy." => "Chat is busy. Wait for the reply to finish.",
                "Under 12 GiB of VRAM free." => "Under 12 GiB of VRAM free.",
                "Cancelled for Steam." => "Cancelled for Steam.",
                _ => "Generation failed. Check llama.cpp and qwen-image services.",
            },
            CSP,
            false,
        ),
        Err(_) => send(
            r,
            400,
            "text/plain",
            "Check prompt, size, image format and file limits.",
            CSP,
            false,
        ),
    }
}
fn main() -> Result<()> {
    let srv = Server::http("127.0.0.1:5031").map_err(anyhow::Error::from_boxed)?;
    thread::scope(|scope| {
        for _ in 0..4 {
            scope.spawn(|| {
                for r in srv.incoming_requests() {
                    handle(r)
                }
            });
        }
    });
    Ok(())
}
#[test]
fn invalid_inputs() {
    for v in [
        json!({"prompt":" "}),
        json!({"prompt":"x","size":"1x1"}),
        json!({"prompt":"a","reference":"bad"}),
    ] {
        assert!(process(v, false).is_err())
    }
    assert!(process(json!({"title":"x","prompt":"a"}), true).is_err());
}
