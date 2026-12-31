use anyhow::{Context, Result, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::io::{self, BufRead, Read, Write};
fn error(message: &str) -> Value {
    json!({"isError":true,"content":[{"type":"text","text":message}]})
}
fn search(query: &str) -> Result<Value> {
    let payload = json!({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":query.trim()}}});
    let mut response = local_ai::client(20)
        .post("https://agent.tinyfish.ai/mcp")
        .header("Accept", "application/json, text/event-stream")
        .header("X-TinyFish-Access-Mode", "keyless")
        .send_json(payload)?;
    ensure!(response.status() == 200);
    let raw = response
        .body_mut()
        .with_config()
        .limit(1000000)
        .read_to_string()?;
    let data = raw
        .lines()
        .find_map(|l| l.strip_prefix("data:"))
        .unwrap_or(&raw);
    let result: Value = serde_json::from_str(data)?;
    let rows: Value = serde_json::from_str(
        result["result"]["content"][0]["text"]
            .as_str()
            .context("content")?,
    )?;
    let mut hits = vec![];
    for row in rows["results"]
        .as_array()
        .context("results")?
        .iter()
        .take(8)
    {
        let url = row["url"].as_str().unwrap_or_default();
        if url.starts_with("https://") || url.starts_with("http://") {
            let mut hit = json!({});
            for key in ["title", "url", "snippet"] {
                hit[key] = json!(
                    row[key]
                        .as_str()
                        .unwrap_or_default()
                        .chars()
                        .take(1000)
                        .collect::<String>()
                )
            }
            hits.push(hit)
        }
    }
    Ok(json!({"content":[{"type":"text","text":json!(hits).to_string()}]}))
}
fn render(body: &Value, gif: bool) -> Result<Value> {
    let (path, mime, magic) = if gif {
        ("gif", "image/gif", &b"GIF89a"[..])
    } else {
        ("generate", "image/png", &b"\x89PNG\r\n\x1a\n"[..])
    };
    let mut response = local_ai::client(665)
        .post(format!("http://127.0.0.1:5031/{path}"))
        .header("Content-Type", "application/json")
        .config()
        .http_status_as_error(false)
        .build()
        .send(serde_json::to_vec(body)?)?;
    if response.status() != 200 {
        let mut msg = vec![];
        response
            .body_mut()
            .as_reader()
            .take(300)
            .read_to_end(&mut msg)?;
        return Ok(error(&String::from_utf8_lossy(&msg)));
    }
    let bytes = response
        .body_mut()
        .with_config()
        .limit(150 * 1024 * 1024)
        .read_to_vec()?;
    if !bytes.starts_with(magic) {
        return Ok(error("Invalid image response."));
    }
    Ok(json!({"content":[{"type":"image","mimeType":mime,"data":STANDARD.encode(bytes)}]}))
}
fn call(name: &str, args: &Value, tools: &[Value]) -> Value {
    match name {
        "web_search" => {
            let q = args["query"].as_str().unwrap_or_default();
            if q.trim().is_empty() || q.chars().count() > 500 {
                return error("Provide a public search query of 1 to 500 characters.");
            }
            return search(q)
                .unwrap_or_else(|_| error("TinyFish search failed. Do not guess links."));
        }
        "create_gif" => {
            if !args.as_object().is_some_and(|m| {
                m.keys()
                    .all(|k| matches!(k.as_str(), "prompt" | "title" | "effect"))
            }) {
                return error("Unsupported GIF arguments.");
            }
            render(args, true)
        }
        "generate_image" => {
            let size = args.get("size").cloned().unwrap_or(json!("1024x1024"));
            if !tools[0]["inputSchema"]["properties"]["size"]["enum"]
                .as_array()
                .unwrap()
                .contains(&size)
            {
                return error("Unsupported output size.");
            }
            let prompt = args["prompt"].as_str().unwrap_or_default();
            if prompt.trim().is_empty() || prompt.chars().count() > 2000 {
                return error("Provide a prompt of up to 2000 characters.");
            }
            let mut body = json!({"size":size,"prompt":prompt});
            if let Some(style) = args.get("style") {
                if !tools[0]["inputSchema"]["properties"]["style"]["enum"]
                    .as_array().unwrap().contains(style)
                {
                    return error("Unsupported image style.");
                }
                body["style"] = style.clone();
                if args.get("size").is_none() {
                    body["size"] = json!("auto");
                }
            }
            render(&body, false)
        }
        _ => return error("Unsupported tool"),
    }
    .unwrap_or_else(|_| error("Image service unavailable. Check qwen-image.service."))
}
fn handle(req: &Value, tools: &[Value]) -> Value {
    let p = &req["params"];
    let mut reply = json!({"jsonrpc":"2.0","id":req["id"]});
    reply["result"] = match req["method"].as_str().unwrap_or_default() {
        "initialize" => {
            let name = if tools.iter().any(|t| t["name"] == "web_search") { "tinyfish" } else { "qwen-image" };
            json!({"protocolVersion":p["protocolVersion"],"serverInfo":{"name":name,"version":"1.0.0"},"capabilities":{"tools":{}}})
        }
        "ping" => json!({}),
        "tools/list" => json!({"tools":tools}),
        "tools/call" if tools.iter().any(|t| t["name"] == p["name"]) => {
            call(p["name"].as_str().unwrap(), &p["arguments"], tools)
        }
        _ => {
            reply["error"] = json!({"code":-32601,"message":"Unknown method or tool"});
            return reply;
        }
    };
    reply
}
fn tools(search: bool) -> Vec<Value> {
    let mut list: Vec<Value> = serde_json::from_str(include_str!("../tools.json")).unwrap();
    list.retain(|tool| (tool["name"] == "web_search") == search);
    list
}
fn main() -> Result<()> {
    let list = tools(std::env::args().any(|a| a == "--search-only"));
    let mut stdout = io::stdout().lock();
    for line in io::stdin().lock().lines() {
        let req: Value = serde_json::from_str(&line?)?;
        if req.get("id").is_some() {
            writeln!(stdout, "{}", handle(&req, &list))?;
            stdout.flush()?
        }
    }
    Ok(())
}
#[test]
fn permissions() {
    assert_eq!(tools(true).len(), 1);
    assert_eq!(tools(true)[0]["name"], "web_search");
    assert_eq!(tools(false).len(), 2);
    let req = json!({"id":1,"method":"tools/call","params":{"name":"web_search","arguments":{}}});
    assert_eq!(handle(&req, &tools(false))["error"]["code"], -32601);
    assert_eq!(handle(&req, &tools(true))["result"]["isError"], true);
    assert_eq!(
        call("create_gif", &json!({"video":"file"}), &tools(false))["isError"],
        true
    );
}
