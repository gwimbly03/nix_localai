use anyhow::{Result, ensure};
use image::{DynamicImage, ImageDecoder, ImageFormat as Format, ImageReader};
use std::io::Cursor;
pub const MAX: usize = 100 * 1024 * 1024;
pub fn decode(data: &[u8], mime: Option<&str>) -> Result<DynamicImage> {
    ensure!(data.len() <= MAX);
    let format = image::guess_format(data)?;
    let actual = match format {
        Format::Png => {
            ensure!(!image::codecs::png::PngDecoder::new(Cursor::new(data))?.is_apng()?);
            "image/png"
        }
        Format::WebP => {
            ensure!(!image::codecs::webp::WebPDecoder::new(Cursor::new(data))?.has_animation());
            "image/webp"
        }
        Format::Jpeg => "image/jpeg",
        _ => anyhow::bail!("Unsupported image"),
    };
    ensure!(mime.is_none_or(|m| m == actual));
    let mut decoder = ImageReader::with_format(Cursor::new(data), format).into_decoder()?;
    let (w, h) = decoder.dimensions();
    ensure!(w.min(h) > 0 && u64::from(w) * u64::from(h) <= 32_000_000 && w.max(h) <= 4 * w.min(h));
    let orientation = decoder.orientation()?;
    let mut im = DynamicImage::from_decoder(decoder)?;
    im.apply_orientation(orientation);
    Ok(DynamicImage::ImageRgb8(im.into_rgb8()))
}
#[test]
fn limits() {
    for (w, h, ok) in [(4, 1, true), (5, 1, false)] {
        let mut b = Cursor::new(vec![]);
        DynamicImage::new_rgb8(w, h)
            .write_to(&mut b, Format::Png)
            .unwrap();
        assert_eq!(decode(b.get_ref(), None).is_ok(), ok);
        assert!(decode(b.get_ref(), Some("image/jpeg")).is_err())
    }
}
