use std::time::Duration;
pub fn client(seconds: u64) -> ureq::Agent {
    ureq::Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(seconds)))
        .build()
        .into()
}
pub mod media;
use anyhow::{Result, ensure};
use tiny_http::{Header, Request, Response};
pub fn header<'a>(r: &'a Request, name: &'static str) -> &'a str {
    let mut list = r.headers().iter().filter(|h| h.field.equiv(name));
    let val = list.next().map_or("", |h| h.value.as_str());
    if list.next().is_some() {
        "duplicate"
    } else {
        val
    }
}
pub fn body(r: &mut Request, max: usize) -> Result<Vec<u8>> {
    let len = r.body_length().unwrap_or_default();
    ensure!(len > 0 && len <= max);
    let mut data = vec![0; len];
    r.as_reader().read_exact(&mut data)?;
    Ok(data)
}
pub fn send(
    r: Request,
    status: u16,
    mime: &str,
    data: impl Into<Vec<u8>>,
    csp: &str,
    private: bool,
) {
    let mut response = Response::from_data(data.into()).with_status_code(status);
    for (k, v) in [
        ("Content-Type", mime),
        ("Cache-Control", "private, no-store"),
        ("X-Frame-Options", "DENY"),
        ("X-Content-Type-Options", "nosniff"),
        ("X-Robots-Tag", "noindex, nofollow, nosnippet, noarchive"),
        (
            "Referrer-Policy",
            if private {
                "same-origin"
            } else {
                "no-referrer"
            },
        ),
        ("Content-Security-Policy", csp),
    ] {
        response.add_header(Header::from_bytes(k, v).unwrap())
    }
    let _ = r.respond(response);
}
pub fn random<const N: usize>() -> [u8; N] {
    use std::io::Read;
    let mut bytes = [0; N];
    std::fs::File::open("/dev/urandom")
        .unwrap()
        .read_exact(&mut bytes)
        .unwrap();
    bytes
}
