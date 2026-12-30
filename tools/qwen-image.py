"""One short-lived CUDA worker per image. No prompt or image history."""

import base64
import io
import json
import math
import os
import secrets
import subprocess
import tempfile
import threading
import time
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode
from PIL import Image, ImageOps
import qwen_gif

MAX_UPLOAD = 100 * 1024**2
# Base64 expansion plus JSON and prompt overhead.
MAX_BODY = 4 * ((MAX_UPLOAD + 2) // 3) + 65536
BUSY = threading.Lock()
SIZES = (
    "768x768",
    "1024x1024",
    "1280x960",
    "960x1280",
    "1344x768",
    "768x1344",
    "1536x1536",
)
STEAM = Path("/run/qwen-image/steam")
SIGMAS = "1.0,0.978453,0.95418,0.926626,0.89508,0.845148,0.704534,0.414568,0.0"
HOSTS = {
    "127.0.0.1:8080",
    "localhost:8080",
    "127.0.0.1:5031",
    "localhost:5031",
}
if tailnet_host := os.getenv("QWEN_TAILNET_HOST"):
    HOSTS.add(tailnet_host)
PAGE = rb"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Qwen Image</title>
<style>
body{margin:6vh auto;padding:0 5vw;max-width:760px;background:#111416;color:#f5f3ee;font:16px system-ui}
small,a{color:#8fe1c3}h1{font-size:clamp(2rem,6vw,3rem);letter-spacing:-.04em;margin:.25em 0 .7em}
textarea,button,select{border:1px solid #414947;border-radius:12px;padding:16px;font:inherit}
select{background:#1d2225;color:inherit;padding:10px;margin:12px 0}
textarea{background:#1d2225;color:inherit;width:100%;box-sizing:border-box;resize:vertical}
button{cursor:pointer;background:#9aeacb;color:#121a17;font-weight:650;margin:14px 12px 0 0}
button:disabled{opacity:.55}img{width:100%;border-radius:16px;margin:1em 0}
</style><small>QWEN IMAGE 2.1 TURBO &nbsp; / &nbsp; LOCAL</small>
<h1>Images &amp; GIFs</h1><form autocomplete=off>
<label>Create <select id=mode>
<option value=image>Still image</option><option value=title>GIF &middot; Animated title</option>
<option value=scene>GIF &middot; Animate a still</option>
<option value=slides>GIF &middot; Slideshow</option><option value=video>GIF &middot; Video clip</option>
</select></label>
<label id=motion hidden>Effect <select id=effect><option value=zoom>Zoom</option>
<option value=pan>Pan</option><option value=fade>Fade</option></select></label>
<p id=hint></p>
<label id=upload>Source <input type=file accept="image/png,image/jpeg,image/webp"></label>
<div id=remote hidden>
<p>Or paste a public HTTPS image or Reddit post link. Only the site you approve receives a request.</p>
<input id=link type=text style="width:95%;padding:10px" maxlength=4096 placeholder="https://i.redd.it/..." spellcheck=false>
<button id=import type=button>Load reference</button>
<img id=preview hidden alt="Imported reference" style="max-width:280px">
</div>
<p>No server history. Download your result before leaving.</p>
<textarea aria-label="Image description or edit instructions" rows=5 required maxlength=2000
placeholder="A glass greenhouse on a cliff above the Pacific at sunrise..."></textarea>
<label id=dimensions>Output size <select name=size>
<option value=auto>Auto &mdash; 1024 &times; 1024 or match reference shape</option>
<!--sizes--></select></label><br>
<button>Generate</button><button type=reset>Clear</button><span role=status></span>
</form>
<img id=result hidden alt="Generated image"><a hidden download="qwen.png">Download PNG</a>
<script>
const $=s=>document.querySelector(s);
const file=$('input'), submit=$('button:not([type])'), mode=$('#mode'), promptBox=$('textarea');
const preview=$('#preview'), link=$('#link');
function discardPreview(){
 if(preview.src)URL.revokeObjectURL(preview.src);
 preview.removeAttribute('src');preview.hidden=true;
}
$('#import').onclick=async ()=>{
 let url=link.value.trim();
 if(!url.startsWith('https://')){$('span').textContent='Paste an HTTPS link.';return}
 for(const el of $('form').elements)el.disabled=true;
 try{
  for(let step=0;step<2;step++){
   if(!confirm('Fetch this exact URL from your PC?\n\n'+url))return;
   $('span').textContent='Loading reference...';
   const res=await fetch('/images/reference',{method:'POST',credentials:'omit',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(url)});
   if(!res.ok)throw Error('Could not import. Try a direct PNG, JPEG or WebP link, or upload the file.');
   if(res.headers.get('Content-Type')==='application/json'){
    url=(await res.json()).candidate;link.value=url;$('span').textContent='Image link found.';continue
   }
   const blob=await res.blob();
   if(blob.type!=='image/png')throw Error('Unexpected reference type.');
   const files=new DataTransfer();
   files.items.add(new File([blob],'reference.png',{type:blob.type}));
   file.files=files.files;
   discardPreview();preview.src=URL.createObjectURL(blob);preview.hidden=false;
   link.value='';$('span').textContent='Reference ready. Describe your changes below.';return
  }
 }catch(err){$('span').textContent=err.message}
 finally{for(const el of $('form').elements)el.disabled=false;configure()}
};
const hints={
 image:'Describe a new image or upload one to edit. PNG, JPEG or WebP up to 100 MiB.',
 title:'Enter a short title to animate, up to 80 characters.',
 scene:'Upload one still or describe a new image. The effect loops over a single frame.',
 slides:'Choose 2 to 8 images in playback order. Frames crossfade and loop.',
 video:'Choose an MP4 or WebM. The first five seconds loop without sound.'
};
function configure(){
 const m=mode.value;
 $('#hint').textContent=hints[m];
 $('#upload').hidden=m==='title';
 $('#remote').hidden=m!=='image'||!['127.0.0.1:8080','localhost:8080'].includes(location.host);
 $('#motion').hidden=m!=='scene';
 $('#dimensions').hidden=m!=='image';
 file.required=['video','slides'].includes(m);
 file.multiple=m==='slides';
 file.accept=m==='video'?'video/mp4,video/webm':'image/png,image/jpeg,image/webp';
 promptBox.hidden=file.required||(m==='scene'&&file.files.length>0);
 promptBox.required=!promptBox.hidden;
 promptBox.maxLength=m==='title'?80:2000;
 promptBox.placeholder=m==='title'?'Your title':'Describe the image or edit';
 submit.textContent=m==='image'?(file.files.length?'Edit locally':'Generate'):'Create GIF';
}
file.onchange=()=>{discardPreview();link.value='';configure()};
mode.onchange=()=>{
 discardPreview();link.value='';file.value=''; promptBox.value=''; configure();
};
configure();
function clearResult(){
 if($('#result').src)URL.revokeObjectURL($('#result').src);
 $('#result').removeAttribute('src'); $('a').removeAttribute('href');
 $('a').hidden=$('#result').hidden=true;
}
$('form').onreset=()=>{discardPreview();clearResult();$('span').textContent='';queueMicrotask(configure)};
window.addEventListener('pagehide',()=>$('form').reset());
function readFile(input){
 return new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onload=()=>resolve(reader.result.split(',')[1]);
  reader.onerror=()=>reject(Error('Cannot read the selected file.'));
  reader.readAsDataURL(input);
 });
}
$('form').onsubmit=async e=>{
 e.preventDefault();
 const files=Array.from(file.files), input=files[0], m=mode.value, text=promptBox.value;
 if(m==='image'&&link.value.trim()){$('span').textContent='Load the reference or clear the link first.';return}
 const limit=m==='video'?25:100;
 if(files.some(f=>f.size>limit*1048576)||files.reduce((n,f)=>n+f.size,0)>limit*1048576){
  $('span').textContent='Limit: '+limit+' MiB total.';return
 }
 if(m==='slides'&&(files.length<2||files.length>8)){$('span').textContent=hints.slides;return}
 clearResult();
 for(const el of e.target.elements)el.disabled=true;
 $('span').textContent='Working locally...';
 try{
  let body;
  if(m==='image'){
   body={prompt:text,size:$('select[name=size]').value};
   if(input)body.reference=await readFile(input);
  }else if(m==='title')body={title:text};
  else if(m==='video')body={video:await readFile(input)};
  else{
   body=input?{images:await Promise.all(files.map(readFile))}:{prompt:text};
   body.effect=$('#effect').value;
  }
  const res=await fetch(location.pathname.replace(/\/$/, "") + (m==='image'?'/generate':'/gif'),{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(body)});
  if(!res.ok)throw Error(await res.text());
  const blob=await res.blob();
  if(!['image/png','image/gif'].includes(blob.type))throw Error('Unexpected image type.');
  $('a').textContent=m==='image'?'Download PNG':'Download GIF';
  $('a').download='qwen.'+blob.type.split('/')[1];
  $('a').href=$('#result').src=URL.createObjectURL(blob);
  $('a').hidden=$('#result').hidden=false;
  $('span').textContent='Ready';
 }catch(err){$('span').textContent=err.message}
 finally{for(const el of e.target.elements)el.disabled=false}
};
</script></html>""".replace(
    b"<!--sizes-->",
    "".join(
        f'<option value="{size}">{size.replace("x", " &times; ")}</option>'
        for size in SIZES
    ).encode(),
)


def router(model=None, *, slots=False):
    conn = HTTPConnection("127.0.0.1", 5030, timeout=30)
    try:
        if slots:
            conn.request("GET", "/slots?" + urlencode({"model": model}))
        elif model is None:
            conn.request("GET", "/models")
        else:
            conn.request(
                "POST",
                "/models/unload",
                json.dumps({"model": model}),
                {"Content-Type": "application/json"},
            )
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("Could not release the chat model. Try again shortly.")
        if slots:
            return json.load(response)
        if model is None:
            return json.load(response)["data"]
    finally:
        conn.close()


def wait_for_vram():
    # CPU offload stages the weights as needed. Leave room for CUDA work buffers.
    deadline = time.monotonic() + 10
    while True:
        try:
            free = int(
                subprocess.check_output(
                    [
                        "/run/current-system/sw/bin/nvidia-smi",
                        "-i",
                        "0",
                        "--query-gpu=memory.free",
                        "--format=csv,noheader,nounits",
                    ],
                    timeout=5,
                )
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Could not verify free GPU memory.") from exc
        if free >= 12 * 1024:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "Under 12 GiB of VRAM free. Close GPU-heavy apps and retry."
            )
        time.sleep(1)


def prepare_reference(encoded):
    if not isinstance(encoded, str):
        raise ValueError
    data = base64.b64decode(encoded, validate=True)
    if len(data) > MAX_UPLOAD:
        raise ValueError
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as source:
        w, h = source.size
        if (
            w * h > 32_000_000
            or max(w, h) > 4 * min(w, h)
            or getattr(source, "is_animated", False)
        ):
            raise ValueError
        image = ImageOps.exif_transpose(source).convert("RGB")
    scale = math.sqrt(1024**2 / (w * h))
    size = tuple(round(side * scale / 32) * 32 for side in image.size)
    image = image.resize(size, Image.Resampling.LANCZOS)
    image.info.clear()
    return image


def generate(prompt, reference=None, size="auto"):
    launch = STEAM.stat().st_mtime_ns if STEAM.exists() else None
    for model in router():
        state = model["status"]["value"]
        if state == "loading" or (
            state == "loaded"
            and any(slot["is_processing"] for slot in router(model["id"], slots=True))
        ):
            raise RuntimeError("Chat is busy. Try again after the reply finishes.")
        if state == "loaded":
            router(model["id"])
    wait_for_vram()
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "prompt.txt").write_text(prompt)
        width, height = reference.size if reference is not None else (1024, 1024)
        if size != "auto":
            width, height = map(int, size.split("x"))
        if reference is not None:
            reference.save(Path(tmp, "reference.png"))
        cmd = [
            os.environ["SD_CLI"],
            "--diffusion-model",
            os.environ["DENOISER"],
            "--llm",
            os.environ["ENCODER"],
            "--vae",
            os.environ["VAE"],
            "--prompt-file",
            "prompt.txt",
            "-W",
            str(width),
            "-H",
            str(height),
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
            str(secrets.randbelow(2**31)),
            "-o",
            "image.png",
        ]
        if reference is not None:
            cmd.extend(["--llm_vision", os.environ["VISION"], "-r", "reference.png"])
        deadline = time.monotonic() + 600
        with subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.DEVNULL) as worker:
            try:
                while worker.poll() is None:
                    if STEAM.exists() and STEAM.stat().st_mtime_ns != launch:
                        raise RuntimeError("Cancelled for Steam.")
                    if time.monotonic() > deadline:
                        raise RuntimeError("Generation timed out.")
                    time.sleep(0.25)
            finally:
                if worker.poll() is None:
                    worker.kill()
            if worker.returncode:
                raise RuntimeError(
                    "Generation failed. Check the qwen-image service log."
                )
        return Path(tmp, "image.png").read_bytes()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, status, data, mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; connect-src 'self'; img-src blob:; "
            "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if (
            self.path not in ("/", "/images", "/images/")
            or self.headers.get("Host") not in HOSTS
        ):
            return self.send(404, b"Not found")
        self.send(200, PAGE, "text/html; charset=utf-8")

    def do_POST(self):
        host = self.headers.get("Host")
        if (
            host not in HOSTS
            or self.path not in ("/generate", "/images/generate", "/gif", "/images/gif")
            or self.headers.get("Content-Type") != "application/json"
            or self.headers.get("Origin")
            not in (None, "http://" + host, "https://" + host)
        ):
            return self.send(403, b"Request denied")
        if not BUSY.acquire(blocking=False):
            return self.send(409, b"Another image is being generated.")
        try:
            if self.path.endswith("/gif"):
                self.process_gif()
            else:
                self.process_image()
        finally:
            BUSY.release()

    def process_gif(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if (
                not isinstance(body, dict)
                or len(body.keys() & {"title", "video", "images", "prompt"}) != 1
            ):
                return self.send(
                    400, b"Choose one title, prompt, image sequence or video."
                )
            if "title" in body:
                data = qwen_gif.encode(qwen_gif.title_card(body["title"]))
            elif "video" in body:
                data = qwen_gif.video_clip(body["video"])
            else:
                effect = body.get("effect", "zoom")
                if effect not in qwen_gif.EFFECTS:
                    raise ValueError
                if "prompt" in body:
                    prompt = body["prompt"]
                    if (
                        not isinstance(prompt, str)
                        or not prompt.strip()
                        or len(prompt) > 2000
                    ):
                        raise ValueError
                    images = [Image.open(io.BytesIO(generate(prompt))).convert("RGB")]
                else:
                    files = body["images"]
                    if not isinstance(files, list) or not 1 <= len(files) <= 8:
                        raise ValueError
                    if not all(isinstance(f, str) for f in files):
                        raise ValueError
                    if sum(len(f) // 4 * 3 - int(f.endswith("=")) - int(f.endswith("==")) for f in files) > MAX_UPLOAD:
                        raise ValueError
                    images = [prepare_reference(f) for f in files]
                data = qwen_gif.encode(
                    qwen_gif.animate(images, effect), len(images) > 1
                )
        except (
            ValueError,
            TypeError,
            OSError,
            SyntaxError,
            Image.DecompressionBombError,
        ):
            return self.send(400, b"Check the GIF input type, length and file size.")
        except RuntimeError as exc:
            return self.send(503, str(exc).encode())
        self.send(200, data, "image/gif")

    def process_image(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            prompt = body["prompt"]
            output_size = body.get("size", "auto")
            if output_size != "auto" and output_size not in SIZES:
                return self.send(400, b"Unsupported output size.")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return self.send(400, b"Enter a prompt of up to 2000 characters.")
        try:
            reference = (
                prepare_reference(body["reference"]) if "reference" in body else None
            )
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            return self.send(
                400,
                b"Use a still PNG, JPEG or WebP up to 100 MiB, 32 MP and 4:1 aspect ratio.",
            )
        try:
            image = generate(prompt, reference, output_size)
        except RuntimeError as exc:
            return self.send(503, str(exc).encode())
        except (OSError, HTTPException, KeyError, ValueError):
            return self.send(503, b"Check llama.cpp and qwen-image services.")
        self.send(200, image, "image/png")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 5031), Handler).serve_forever()
