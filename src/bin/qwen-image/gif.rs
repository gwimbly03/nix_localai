use super::*;
use ab_glyph::{Font, FontArc, ScaleFont, point};
use image::{
    Delay, Frame, Rgba, RgbaImage,
    codecs::gif::{GifEncoder, Repeat},
    imageops,
};
use std::f32::consts::TAU;

fn frame(enc: &mut GifEncoder<&mut Vec<u8>>, im: RgbaImage, ms: u32) -> Result<()> {
    enc.encode_frame(Frame::from_parts(
        im,
        0,
        0,
        Delay::from_numer_denom_ms(ms, 1),
    ))?;
    Ok(())
}
fn title(enc: &mut GifEncoder<&mut Vec<u8>>, text: &str) -> Result<()> {
    ensure!(!text.trim().is_empty() && text.chars().count() <= 80);
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let font = FontArc::try_from_vec(fs::read(env::var("GIF_FONT")?)?)?;
    let (f, width) = (12..=44)
        .rev()
        .step_by(2)
        .find_map(|s| {
            let f = font.as_scaled(s as f32);
            let w = text
                .chars()
                .map(|c| f.h_advance(f.glyph_id(c)))
                .sum::<f32>();
            (w <= 428.).then_some((f, w))
        })
        .context("title")?;
    let canvas = RgbaImage::from_fn(480, 320, |x, y| {
        let r = (x as f32 - 240.).hypot(y as f32 - 160.);
        if [74., 98., 122.].iter().any(|v| (r - v).abs() < 0.6) {
            Rgba([37, 53, 73, 255])
        } else {
            Rgba([12, 19, 33, 255])
        }
    });
    for i in 0..32 {
        let a = TAU * i as f32 / 32.;
        let mut im = canvas.clone();
        for (j, color) in [
            [143, 243, 205, 255],
            [255, 190, 121, 255],
            [169, 183, 255, 255],
        ]
        .into_iter()
        .enumerate()
        {
            let phase = a + j as f32 * TAU / 3.;
            let radius = 74. + 24. * j as f32;
            let (x, y) = (
                (240. + radius * phase.cos()) as i32,
                (160. + radius * phase.sin()) as i32,
            );
            for dx in -7..=7 {
                for dy in -7..=7 {
                    if dx * dx + dy * dy <= (5 + j as i32).pow(2) {
                        im.put_pixel((x + dx) as u32, (y + dy) as u32, Rgba(color))
                    }
                }
            }
        }
        let mut x = 240. - width / 2.;
        for c in text.chars() {
            let mut g = f.scaled_glyph(c);
            g.position = point(x, 160. + 6. * a.sin() + (f.ascent() + f.descent()) / 2.);
            x += f.h_advance(g.id);
            if let Some(outline) = font.outline_glyph(g) {
                let b = outline.px_bounds();
                outline.draw(|u, v, alpha| {
                    let px = b.min.x as i32 + u as i32;
                    let py = b.min.y as i32 + v as i32;
                    if let Some(p) = im.get_pixel_mut_checked(px as u32, py as u32) {
                        *p = blend(*p, Rgba([243, 250, 252, 255]), alpha)
                    }
                })
            }
        }
        frame(enc, im, 80)?
    }
    Ok(())
}
fn blend(a: Rgba<u8>, b: Rgba<u8>, t: f32) -> Rgba<u8> {
    Rgba(std::array::from_fn(|i| {
        (a[i] as f32 * (1. - t) + b[i] as f32 * t).round() as u8
    }))
}
fn animate(
    enc: &mut GifEncoder<&mut Vec<u8>>,
    images: Vec<DynamicImage>,
    effect: &str,
) -> Result<()> {
    let first = images[0].thumbnail(480, 480);
    let (w, h) = (first.width(), first.height());
    if images.len() > 1 {
        let slides: Vec<_> = images
            .into_iter()
            .map(|im| im.resize_to_fill(w, h, FilterType::Lanczos3).into_rgba8())
            .collect();
        for (i, a) in slides.iter().enumerate() {
            let b = &slides[(i + 1) % slides.len()];
            frame(enc, a.clone(), 800)?;
            for j in 1..6 {
                frame(
                    enc,
                    RgbaImage::from_fn(w, h, |x, y| blend(a[(x, y)], b[(x, y)], j as f32 / 6.)),
                    80,
                )?
            }
        }
    } else {
        let src = first.into_rgba8();
        for i in 0..32 {
            let t = (1. - (TAU * i as f32 / 32.).cos()) / 2.;
            let im = if effect == "fade" {
                RgbaImage::from_fn(w, h, |x, y| {
                    blend(src[(x, y)], Rgba([8, 17, 35, 255]), 0.85 * t)
                })
            } else {
                let scale = if effect == "pan" { 1.25 } else { 1. + 0.2 * t };
                let (w2, h2) = (
                    (w as f32 * scale).round() as u32,
                    (h as f32 * scale).round() as u32,
                );
                let expanded = imageops::resize(&src, w2, h2, FilterType::CatmullRom);
                let x = if effect == "pan" {
                    ((w2 - w) as f32 * t) as u32
                } else {
                    (w2 - w) / 2
                };
                imageops::crop_imm(&expanded, x, (h2 - h) / 2, w, h).to_image()
            };
            frame(enc, im, 80)?
        }
    }
    Ok(())
}
fn video(data: Vec<u8>) -> Result<Vec<u8>> {
    ensure!(!data.is_empty() && data.len() <= 25 * 1024 * 1024);
    let tmp = tempfile::tempdir()?;
    fs::write(tmp.path().join("clip"), data)?;
    let status=Command::new(env!("TIMEOUT_BIN")).args(["-k","2","30"]).arg(env::var("GIF_FFMPEG")?).current_dir(tmp.path()).stderr(Stdio::null()).args(["-nostdin","-v","error","-protocol_whitelist","file","-format_whitelist","mov,mp4,m4a,3gp,3g2,mj2,matroska,webm","-threads","2","-i","clip","-an","-sn","-dn","-map_metadata","-1","-vf","trim=duration=5,setpts=PTS-STARTPTS,fps=10,scale=480:480:force_original_aspect_ratio=decrease:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer","-frames:v","50","-loop","0","output.gif"]).status()?;
    ensure!(status.success());
    Ok(fs::read(tmp.path().join("output.gif"))?)
}
pub fn render(v: &Value) -> Result<Vec<u8>> {
    ensure!(
        ["title", "video", "images", "prompt"]
            .iter()
            .filter(|k| v.get(**k).is_some())
            .count()
            == 1
    );
    if let Some(clip) = v.get("video") {
        return video(STANDARD.decode(clip.as_str().context("video")?)?);
    }
    let mut out = vec![];
    let mut enc = GifEncoder::new_with_speed(&mut out, 10);
    enc.set_repeat(Repeat::Infinite)?;
    if let Some(t) = v.get("title") {
        title(&mut enc, t.as_str().context("title")?)?
    } else {
        let effect = v
            .get("effect")
            .map_or(Some("zoom"), Value::as_str)
            .context("effect")?;
        ensure!(matches!(effect, "fade" | "pan" | "zoom"));
        let mut images = vec![];
        if let Some(arr) = v.get("images") {
            let files = arr.as_array().context("images")?;
            ensure!((1..=8).contains(&files.len()));
            let mut total = 0;
            for file in files {
                let data = STANDARD.decode(file.as_str().context("file")?)?;
                total += data.len();
                ensure!(total <= MAX);
                images.push(reference(&data)?)
            }
        } else {
            images.push(decode(
                &generate(prompt(v)?, None, None).context("generation")?,
                None,
            )?)
        }
        animate(&mut enc, images, effect)?
    }
    drop(enc);
    Ok(out)
}
#[test]
fn gif_frames() {
    use image::AnimationDecoder;
    let mut out = vec![];
    animate(
        &mut GifEncoder::new(&mut out),
        vec![DynamicImage::new_rgb8(32, 24)],
        "fade",
    )
    .unwrap();
    let frames = image::codecs::gif::GifDecoder::new(std::io::Cursor::new(out))
        .unwrap()
        .into_frames()
        .collect_frames()
        .unwrap();
    assert_eq!(frames.len(), 32);
}
