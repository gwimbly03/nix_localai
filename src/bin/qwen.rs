use anyhow::{Result, bail, ensure};
use rustyline::{DefaultEditor, error::ReadlineError};
use serde_json::{Value, json};
use std::io::{self, BufRead, BufReader, IsTerminal, Read, Write};

fn stream(input: impl BufRead, mut output: impl Write) -> Result<String> {
    let mut answer = String::new();
    for line in input.lines() {
        let line = line?;
        let Some(data) = line.strip_prefix("data:") else {
            continue;
        };
        if data.trim() == "[DONE]" {
            ensure!(!answer.is_empty(), "No answer returned.");
            writeln!(output)?;
            return Ok(answer);
        }
        let event: Value = serde_json::from_str(data)?;
        if let Some(e) = event.get("error") {
            bail!("{e}")
        }
        if let Some(choices) = event["choices"].as_array() {
            for choice in choices {
                if let Some(text) = choice["delta"]["content"].as_str() {
                    write!(output, "{text}")?;
                    output.flush()?;
                    answer.push_str(text)
                }
            }
        }
    }
    bail!("Response stream ended early.")
}
fn reply(messages: &[Value], model: &str) -> Result<String> {
    let mut request = Vec::with_capacity(messages.len() + 1);
    if let Some(prompt) = option_env!("LOCAL_AI_GUIDANCE") {
        request.push(json!({"role":"system","content":prompt}));
    }
    request.extend_from_slice(messages);
    let response = local_ai::client(3600)
        .post("http://127.0.0.1:5030/v1/chat/completions")
        .send_json(json!({"model":model,"messages":request,"stream":true}))?;
    stream(
        BufReader::new(response.into_body().into_reader()),
        io::stdout().lock(),
    )
}
fn main() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let mut name = "Qwen";
    let mut profile = "balanced".to_owned();
    let mut words = vec![];
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--muse" => name = "Muse",
            "--nemo" => name = "Nemo",
            "-h" | "--help" => {
                println!(
                    "{} [--profile fast|balanced|deep] [prompt ...]\nPipe text or chat interactively with /clear and /exit.",
                    name.to_lowercase()
                );
                return Ok(());
            }
            "--" => {
                words.extend(args);
                break;
            }
            "--profile" => {
                profile = args
                    .next()
                    .ok_or_else(|| anyhow::anyhow!("Missing profile"))?
            }
            a if a.starts_with("--profile=") => profile = a[10..].into(),
            a if a.starts_with('-') && a != "-" => bail!("Unknown argument {a}"),
            _ => words.push(arg),
        }
    }
    let suffix = match profile.as_str() {
        "fast" => "-Fast",
        "balanced" => "",
        "deep" => "-Deep",
        _ => bail!("Expected fast, balanced or deep"),
    };
    let base = match name {
        "Nemo" => "NemoChonk-Nano-95B-A7B-Preview",
        "Muse" => "Muse-Glimmer-1.5-30B-Uncensored",
        _ => "Qwen4-35B-A3B-Uncensored",
    };
    let model = format!("{base}{suffix}");
    let mut prompt = words.join(" ");
    if !io::stdin().is_terminal() {
        let mut buf = String::new();
        io::stdin().read_to_string(&mut buf)?;
        if !buf.is_empty() {
            if !prompt.is_empty() {
                prompt.push_str("\n\n")
            }
            prompt.push_str(&buf)
        }
        ensure!(
            !prompt.trim().is_empty(),
            "Provide a prompt or pipe text into qwen."
        )
    }
    if !prompt.is_empty() {
        reply(&[json!({"role":"user","content":prompt})], &model)?;
        return Ok(());
    }
    let mut editor = DefaultEditor::new()?;
    let mut history = vec![];
    loop {
        let line = match editor.readline("You> ") {
            Ok(s) => s,
            Err(ReadlineError::Eof | ReadlineError::Interrupted) => break,
            Err(e) => return Err(e.into()),
        };
        match line.trim() {
            "/exit" | "/quit" => break,
            "/clear" => {
                history.clear();
                editor.clear_history()?;
            }
            "" => (),
            text => {
                editor.add_history_entry(text)?;
                history.push(json!({"role":"user","content":text}));
                print!("{name}> ");
                io::stdout().flush()?;
                let answer = reply(&history, &model)?;
                history.push(json!({"role":"assistant","content":answer}));
            }
        }
    }
    Ok(())
}
#[test]
fn final_text_only() {
    let input=b"data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hidden\",\"content\":\"ok\"}}]}\ndata: [DONE]\n";
    let mut out = vec![];
    assert_eq!(stream(&input[..], &mut out).unwrap(), "ok");
    assert_eq!(out, b"ok\n");
    assert!(stream(&b"data: {}\n"[..], io::sink()).is_err());
}
