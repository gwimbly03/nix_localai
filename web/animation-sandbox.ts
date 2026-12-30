import { buildSandboxHarness } from './sandbox-harness';
import type { OpenAIToolDefinition, ToolExecutionResult } from '#lib/types/index.ts';

export const animationTool: OpenAIToolDefinition = {
  type: 'function',
  function: {
    name: 'animate_local_image',
    description: 'Animate a still as a looping GIF. The user selects a local file at run time. Supply only the JS body for one frame. Available: ctx (2D canvas already containing the original), image (ImageBitmap), w, h, t (phase 0 to <1 over 24 frames). No DOM, files, imports or network. Use for requested local image animations.',
    parameters: { type: 'object', required: ['code'], properties: {
      code: { type: 'string', description: 'JavaScript Canvas 2D drawing commands for each frame.' }
    }}
  }
};

function choose(signal?: AbortSignal): Promise<File | undefined> {
  return new Promise(resolve => {
    const dialog = document.createElement('dialog');
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'image/png,image/jpeg,image/webp';
    const cancel = document.createElement('button');
    cancel.textContent = 'Cancel';
    dialog.append('Choose one still for the animation sandbox. The resulting GIF will appear in chat.',
      document.createElement('hr'), input, cancel);
    const close = () => dialog.close();
    cancel.onclick = close;
    input.onchange = close;
    dialog.onclose = () => {
      signal?.removeEventListener('abort', close);
      dialog.remove();
      resolve(input.files?.[0]);
    };
    document.body.append(dialog);
    dialog.showModal();
    if (signal?.aborted) close();
    else signal?.addEventListener('abort', close, { once: true });
  });
}

// GIF89a with a shared palette so static colors stay stable between frames.
function gif(w: number, h: number, frames: Uint8Array[], palette: Uint8Array) {
  const out: number[] = [];
  const word = (n: number) => out.push(n & 255, n >> 8);
  const text = (s: string) => { for (const c of s) out.push(c.charCodeAt(0)); };
  text('GIF89a'); word(w); word(h); out.push(247, 0, 0);
  out.push(...palette);
  out.push(33,255,11); text('NETSCAPE2.0'); out.push(3,1,0,0,0);
  for (const pixels of frames) {
    out.push(33,249,4,4,8,0,0,0,44,0,0,0,0); word(w); word(h); out.push(0,8);
    let bits = 0, count = 0, width = 9, next = 258;
    const bytes: number[] = [];
    const dict = new Map<number, number>();
    const emit = (code: number) => {
      bits |= code << count; count += width;
      while (count >= 8) { bytes.push(bits & 255); bits >>>= 8; count -= 8; }
      if (next === (1 << width) && width < 12) width++;
    };
    emit(256);
    let prefix = pixels[0];
    for (let i = 1; i < pixels.length; i++) {
      const k = prefix * 256 + pixels[i];
      const match = dict.get(k);
      if (match !== undefined) { prefix = match; continue; }
      emit(prefix);
      if (next < 4096) dict.set(k, next++);
      else { emit(256); dict.clear(); next = 258; width = 9; }
      prefix = pixels[i];
    }
    emit(prefix); emit(257);
    if (count) bytes.push(bits & 255);
    for (let i = 0; i < bytes.length; i += 255) {
      const block = bytes.slice(i, i+255);
      out.push(block.length, ...block);
    }
    out.push(0);
  }
  out.push(59);
  return new Blob([Uint8Array.from(out)], { type: 'image/gif' });
}

export function renderFrames(source: string, w: number, h: number, code: string, signal?: AbortSignal): Promise<Blob> {
  // The model's code is passed as data after the opaque iframe loads.
  const program = `
    const raw = Uint8Array.from(atob(${JSON.stringify(source)}), c => c.charCodeAt(0));
    const image = await createImageBitmap(new Blob([raw], {type:'image/png'}));
    const w = ${w}, h = ${h}, images = [], samples = [];
    const draw = new Function('ctx','image','w','h','t',${JSON.stringify(code)});
    for (let i=0; i<24; i++) {
      const ctx = new OffscreenCanvas(w,h).getContext('2d', {willReadFrequently:true});
      ctx.drawImage(image,0,0,w,h);
      draw(ctx,image,w,h,i/24);
      const rgba = ctx.getImageData(0,0,w,h).data;
      images.push(rgba);
      // Sample every frame, shifting the sampling grid to cover fine detail.
      const step = Math.max(1, Math.ceil(w*h/3000));
      for (let p=i%step; p<w*h; p+=step) samples.push(rgba.subarray(p*4,p*4+3));
    }
    // Median cut along the largest color range, favoring populated boxes.
    function box(colors) {
      const lo=[255,255,255], hi=[0,0,0];
      for (const c of colors) for (let k=0;k<3;k++) {
        lo[k]=Math.min(lo[k],c[k]); hi[k]=Math.max(hi[k],c[k]);
      }
      const range=hi.map((v,k)=>v-lo[k]);
      const span=Math.max(...range);
      return {colors, axis:range.indexOf(span), score:span*Math.sqrt(colors.length)};
    }
    const boxes=[box(samples)];
    while (boxes.length<256) {
      let best=0;
      for (let j=1;j<boxes.length;j++) if (boxes[j].score>boxes[best].score) best=j;
      const {colors,axis,score}=boxes[best];
      if (!score) break;
      colors.sort((a,b)=>a[axis]-b[axis]);
      const mid=colors.length>>1;
      boxes[best]=box(colors.slice(0,mid));
      boxes.push(box(colors.slice(mid)));
    }
    const palette=new Uint8Array(768);
    boxes.forEach(({colors},i)=>{
      for (let k=0;k<3;k++) palette[3*i+k]=Math.round(colors.reduce((s,c)=>s+c[k],0)/colors.length);
    });
    // Cache the nearest palette color per 6-bit RGB cell. The small ordered
    // dither stays fixed in screen space to avoid flickering in gradients.
    const cache=new Int16Array(1<<18).fill(-1);
    const bayer=[0,8,2,10,12,4,14,6,3,11,1,9,15,7,13,5];
    const channel=(value,d)=>Math.max(0,Math.min(255,value+d))>>2;
    const frames=images.map(rgba=>{
      const bytes = new Uint8Array(w*h);
      for (let j=0; j<bytes.length; j++) {
        const d=(bayer[((j%w)&3)+4*((j/w)&3)]-7.5)*0.5;
        const r=channel(rgba[4*j],d), g=channel(rgba[4*j+1],d), b=channel(rgba[4*j+2],d);
        const key=(r<<12)|(g<<6)|b;
        if (cache[key]<0) {
          let best=Infinity;
          for (let i=0;i<boxes.length;i++) {
            const dr=r*4+1.5-palette[i*3], dg=g*4+1.5-palette[i*3+1], db=b*4+1.5-palette[i*3+2];
            const cost=dr*dr+dg*dg+db*db;
            if (cost<best) {best=cost;cache[key]=i;}
          }
        }
        bytes[j]=cache[key];
      }
      return bytes;
    });
    self.postMessage({frames,palette});
  `;
  return new Promise((resolve, reject) => {
    const iframe = document.createElement('iframe');
    iframe.sandbox.add('allow-scripts');
    iframe.hidden = true;
    iframe.srcdoc = buildSandboxHarness('');
    function cleanup() {
      clearTimeout(timer);
      window.removeEventListener('message', receive);
      signal?.removeEventListener('abort', abort);
      iframe.remove();
    }
    function abort() { cleanup(); reject(new Error('Animation stopped or timed out.')); }
    function receive(event: MessageEvent) {
      if (event.source !== iframe.contentWindow || event.origin !== 'null') return;
      cleanup();
      const frames = event.data?.frames;
      const palette = event.data?.palette;
      if (!(palette instanceof Uint8Array) || palette.length !== 768 ||
          !Array.isArray(frames) || frames.length !== 24 ||
          !Array.from(frames).every(f => f instanceof Uint8Array && f.length === w*h)) {
        reject(new Error('Animation failed. Check the frame drawing commands.'));
        return;
      }
      try { resolve(gif(w,h,frames,palette)); } catch (error) { reject(error); }
    }
    const timer = setTimeout(abort, 15000);
    if (signal?.aborted) return abort();
    signal?.addEventListener('abort',abort,{once:true});
    window.addEventListener('message', receive);
    iframe.onload = () => iframe.contentWindow?.postMessage({code:program}, '*');
    document.body.append(iframe);
  });
}

export async function animate(code: unknown, signal?: AbortSignal): Promise<ToolExecutionResult> {
  if (typeof code !== 'string' || !code.trim() || code.length > 24000)
    return {content:'Supply drawing commands up to 24000 characters.', isError:true};
  const file = await choose(signal);
  if (!file || signal?.aborted) return {content:'User cancelled. Do not retry.', isError:true};
  if (!['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 100*1024**2)
    return {content:'Choose a PNG, JPEG or WebP up to 100 MiB.', isError:true};
  const image = await createImageBitmap(file);
  const canvas = document.createElement('canvas');
  const scale = Math.min(1, 480/Math.max(image.width,image.height));
  canvas.width = Math.max(1,Math.round(image.width*scale));
  canvas.height = Math.max(1,Math.round(image.height*scale));
  canvas.getContext('2d')!.drawImage(image,0,0,canvas.width,canvas.height);
  image.close();
  const blob = await renderFrames(canvas.toDataURL().split(',')[1],canvas.width,canvas.height,code,signal);
  return new Promise((resolve,reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({content:String(reader.result),isError:false});
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}
