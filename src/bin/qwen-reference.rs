use anyhow::{Context, Result, ensure};
use local_ai::{body, header, media, send};
use regex::Regex;
use std::{
    fs,
    io::Cursor,
    net::{Ipv4Addr, ToSocketAddrs},
    process::Command,
};
use tiny_http::{Method, Request, Server};
fn host(url: &str) -> Result<String> {
    ensure!(
        url.is_ascii() && url.len() <= 4096 && !url.bytes().any(|b| b <= 32 || b == 127 || b == 92)
    );
    let domain = url
        .strip_prefix("https://")
        .context("https")?
        .split(['/', '?', '#'])
        .next()
        .unwrap();
    ensure!(Regex::new(r"^(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}$")?.is_match(domain));
    Ok(domain.to_ascii_lowercase())
}
fn public(ip: Ipv4Addr) -> bool {
    !ip.is_private()
        && !ip.is_loopback()
        && !ip.is_link_local()
        && !ip.is_documentation()
        && !matches!(
            ip.octets(),
            [0 | 224..=255, ..]
                | [100, 64..=127, ..]
                | [192, 0, 0, _]
                | [192, 88, 99, _]
                | [198, 18..=19, ..]
        )
}
fn candidate(data: &[u8]) -> Result<Vec<u8>> {
    let html = String::from_utf8_lossy(data);
    let property = Regex::new(r#"(?i)\sproperty\s*=\s*["']og:image["']"#)?;
    let content = Regex::new(r#"(?i)\scontent\s*=\s*["']([^"']+)["']"#)?;
    for tag in Regex::new(r"(?i)<meta\s[^>]*>")?.find_iter(&html) {
        if property.is_match(tag.as_str())
            && let Some(m) = content.captures(tag.as_str())
        {
            let link = m[1].replace("&amp;", "&");
            ensure!(matches!(
                host(&link)?.as_str(),
                "i.redd.it" | "preview.redd.it" | "external-preview.redd.it" | "i.redditmedia.com"
            ));
            return Ok(serde_json::to_vec(&serde_json::json!({"candidate":link}))?);
        }
    }
    anyhow::bail!("no image")
}
fn fetch(url: &str) -> Result<(&'static str, Vec<u8>)> {
    let domain = host(url)?;
    let ips: Vec<_> = format!("{domain}.:443")
        .to_socket_addrs()?
        .filter_map(|s| {
            if let std::net::IpAddr::V4(ip) = s.ip() {
                Some(ip)
            } else {
                None
            }
        })
        .collect();
    ensure!(!ips.is_empty() && ips.iter().copied().all(public));
    let tmp = tempfile::tempdir()?;
    let file = tmp.path().join("image");
    // Disable curl configuration, proxies, globbing and redirects. Preserve SNI.
    let out = Command::new(env!("CURL_BIN"))
        .args([
            "-q",
            "-4",
            "--globoff",
            "--silent",
            "--proto",
            "=https",
            "--noproxy",
            "*",
            "--connect-timeout",
            "10",
            "--max-time",
            "30",
            "--max-filesize",
            "104857600",
            "--resolve",
            &format!("{domain}:443:{}", ips[0]),
            "-A",
            "LocalReferenceReader/1.0",
            "-w",
            "%{http_code} %{content_type}",
            "-o",
        ])
        .arg(&file)
        .arg("--")
        .arg(url)
        .output()?;
    ensure!(out.status.success());
    let mime = std::str::from_utf8(&out.stdout)?
        .strip_prefix("200 ")
        .context("status")?
        .split(';')
        .next()
        .unwrap()
        .trim();
    if mime == "text/html" {
        ensure!(
            matches!(
                domain.as_str(),
                "reddit.com" | "www.reddit.com" | "old.reddit.com"
            ) && file.metadata()?.len() <= 2097152
        );
        return Ok(("application/json", candidate(&fs::read(file)?)?));
    }
    let mut im = media::decode(&fs::read(file)?, Some(mime))?;
    if im.width().max(im.height()) > 2048 {
        im = im.thumbnail(2048, 2048)
    }
    let mut png = Cursor::new(vec![]);
    im.write_to(&mut png, image::ImageFormat::Png)?;
    Ok(("image/png", png.into_inner()))
}
fn allowed(r: &Request) -> bool {
    let h = header(r, "Host");
    r.method() == &Method::Post
        && r.url() == "/images/reference"
        && matches!(h, "127.0.0.1:8080" | "localhost:8080")
        && header(r, "Origin") == format!("http://{h}")
        && header(r, "Sec-Fetch-Site") == "same-origin"
        && header(r, "Content-Type") == "application/json"
}
fn main() -> Result<()> {
    for mut req in Server::http("127.0.0.1:5032")
        .map_err(anyhow::Error::from_boxed)?
        .incoming_requests()
    {
        let (code, mime, data) = if !allowed(&req) {
            (403, "text/plain", vec![])
        } else {
            match body(&mut req, 8192).and_then(|b| fetch(&serde_json::from_slice::<String>(&b)?)) {
                Ok((m, d)) => (200, m, d),
                Err(_) => (400, "text/plain", vec![]),
            }
        };
        send(req, code, mime, data, "default-src 'none'", false)
    }
    Ok(())
}
#[test]
fn boundaries() {
    for s in [
        "https://127.0.0.1",
        "http://example.org",
        "https://user@example.org",
        "https://example.org:443",
        "https://example.org\\@localhost",
    ] {
        assert!(host(s).is_err())
    }
    for addr in [
        "127.0.0.1",
        "169.254.169.254",
        "100.64.1.1",
        "192.168.0.1",
        "224.0.0.1",
    ] {
        assert!(!public(addr.parse().unwrap()))
    }
    assert!(candidate(br#"<meta property="og:image" content="https://example.com/a">"#).is_err());
    assert!(candidate(br#"<meta property="og:image" content="https://i.redd.it/a">"#).is_ok());
}
