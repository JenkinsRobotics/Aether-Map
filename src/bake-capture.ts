import { ArrayBufferTarget, Muxer } from 'mp4-muxer';
import type { MapShow } from './document';
import { bakeShow, bakeSize } from './bake';
import { outputChannel, type ChannelMessage } from './output-session';
import { sceneSize } from './scene-size';
import { timelineDuration } from './timelines';

export const BAKE_FPS = 30;

/** Chrome's tab capture cropped to one element (Region Capture). */
declare const CropTarget: { fromElement(element: Element): Promise<unknown> } | undefined;
declare const MediaStreamTrackProcessor: new (init: { track: MediaStreamTrack }) => { readable: ReadableStream<VideoFrame> };

const nextFrame = (win: Window) => new Promise<void>(resolve => win.requestAnimationFrame(() => resolve()));
const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));

/**
 * Render one scene into an MP4, frame by frame. The real output renderer draws
 * each frame in a frame on this page, paused at that instant, and this tab's own
 * capture records it, so the video is exactly what a player would draw:
 * generators, warps and masks included. It runs slower than real time and
 * needs Chrome, which offers capturing one element of the current tab.
 */
export async function recordBake(show: MapShow, sceneID: string, box: { width: number; height: number },
  progress: (done: number, total: number) => void, signal?: AbortSignal) {
  const scene = show.scenes.find(s => s.id === sceneID);
  if (!scene) throw new Error('That scene no longer exists.');
  if (typeof CropTarget === 'undefined' || typeof MediaStreamTrackProcessor === 'undefined' || typeof VideoEncoder === 'undefined')
    throw new Error('Baking needs Chrome: open Aether Map in Chrome on this computer to bake. Safari and Firefox cannot record one part of a page.');
  const program = bakeShow(show, sceneID), size = bakeSize(sceneSize(show, scene), box);
  const durationS = Math.max(timelineDuration(program), 1 / BAKE_FPS), total = Math.max(1, Math.round(durationS * BAKE_FPS));
  // Small enough for a slow player's network: about 2 Mbit/s at 720p, 6 at 1080p.
  const codec = size.width * size.height <= 1280 * 720 ? 'avc1.4d401f' : 'avc1.4d4028';
  const config: VideoEncoderConfig = { codec, width: size.width, height: size.height, bitrate: size.width * size.height * BAKE_FPS * (size.width * size.height <= 1280 * 720 ? 0.07 : 0.1), framerate: BAKE_FPS, avc: { format: 'avc' } };
  if (!(await VideoEncoder.isConfigSupported(config)).supported) throw new Error(`This browser cannot encode ${size.width} × ${size.height} video.`);

  const session = `bake-${crypto.randomUUID()}`, channel = new BroadcastChannel(outputChannel(session));
  const cover = document.createElement('div');
  cover.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:#000;color:#fff;font:14px system-ui';
  const fit = Math.min(1, (innerWidth - 32) / size.width, (innerHeight - 80) / size.height);
  const frame = document.createElement('iframe');
  frame.title = 'Bake preview';
  // Scaled to fit for the eye; the iframe still renders at the bake's own size.
  frame.style.cssText = `position:absolute;left:50%;top:calc(50% - 20px);width:${size.width}px;height:${size.height}px;border:0;background:#000;transform:translate(-50%,-50%) scale(${fit})`;
  const status = document.createElement('p');
  status.style.cssText = 'position:absolute;left:0;right:0;bottom:16px;margin:0;text-align:center';
  status.textContent = `Baking ${scene.name}… keep this tab in front.`;
  // The render as it happens, with how far along it is.
  const bar = document.createElement('div'), fill = document.createElement('div');
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Bake progress');
  bar.style.cssText = 'position:absolute;left:25%;right:25%;bottom:44px;height:8px;border-radius:4px;background:#2a3142;overflow:hidden';
  fill.style.cssText = 'height:100%;width:0;background:#1f6feb';
  bar.append(fill);
  cover.append(frame, bar, status);
  document.body.append(cover);
  const stream: MediaStream[] = [];
  try {
    const hello = new Promise<void>(resolve => { channel.onmessage = (e: MessageEvent<ChannelMessage>) => { if (e.data?.type === 'hello') resolve(); }; });
    frame.src = `${location.pathname}?${new URLSearchParams({ output: '1', session, bake: '1' })}`;
    await hello;
    const seek = (timeS: number) => channel.postMessage({ type: 'show', show: program, previewMode: 'visualization', transport: { playing: false, timeS, anchorMs: Date.now() } } satisfies ChannelMessage);
    seek(0);
    stream.push(await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: 60 }, audio: false, preferCurrentTab: true } as DisplayMediaStreamOptions));
    const track = stream[0].getVideoTracks()[0] as MediaStreamTrack & { cropTo(target: unknown): Promise<void> };
    await track.cropTo(await CropTarget.fromElement(frame));
    // Keep the newest captured frame; count arrivals so a step can wait for a fresh one.
    let latest: VideoFrame | null = null, arrived = 0, ended = false;
    const reader = new MediaStreamTrackProcessor({ track }).readable.getReader();
    void (async () => { for (;;) { const { value, done } = await reader.read(); if (done) { ended = true; return; } latest?.close(); latest = value; arrived++; } })();
    for (const started = Date.now(); !arrived && Date.now() - started < 5000;) await sleep(20);

    const target = new ArrayBufferTarget();
    const muxer = new Muxer({ target, video: { codec: 'avc', width: size.width, height: size.height, frameRate: BAKE_FPS }, fastStart: 'in-memory' });
    let failure: Error | null = null;
    const encoder = new VideoEncoder({ output: (chunk, meta) => muxer.addVideoChunk(chunk, meta), error: e => { failure = e; } });
    encoder.configure(config);
    const canvas = new OffscreenCanvas(size.width, size.height), paint = canvas.getContext('2d')!;
    const win = frame.contentWindow!;
    for (let i = 0; i < total; i++) {
      if (signal?.aborted) throw new DOMException('Baking stopped.', 'AbortError');
      if (ended) throw new Error('Sharing stopped, so baking stopped.');
      if (failure) throw failure;
      const timeS = i / BAKE_FPS;
      seek(timeS);
      // The output marks the frame it rendered; then every video must have landed on it.
      for (const started = Date.now(); ; await nextFrame(win)) {
        const doc = frame.contentDocument!;
        const media = [...doc.querySelectorAll('video')], images = [...doc.querySelectorAll('img')];
        if (doc.querySelector('.map-output')?.getAttribute('data-frame') === String(timeS)
          && media.every(v => !v.seeking && v.readyState >= 2) && images.every(img => img.complete)) break;
        if (Date.now() - started > 15000) throw new Error(`Frame ${i + 1} would not finish loading its media.`);
      }
      await nextFrame(win); await nextFrame(win);
      // ponytail: a fresh capture or 150 ms; unchanged pictures send no new frames.
      const before = arrived;
      for (const started = Date.now(); arrived < before + 2 && Date.now() - started < 150;) await sleep(10);
      if (!latest) throw new Error('Nothing was captured. Choose this tab when the browser asks.');
      paint.drawImage(latest, 0, 0, size.width, size.height);
      const picture = new VideoFrame(canvas, { timestamp: Math.round(i * 1e6 / BAKE_FPS), duration: Math.round(1e6 / BAKE_FPS) });
      encoder.encode(picture, { keyFrame: i % (BAKE_FPS * 2) === 0 });
      picture.close();
      while (encoder.encodeQueueSize > 8) await sleep(5);
      progress(i + 1, total);
      const percent = Math.round((i + 1) / total * 100);
      fill.style.width = `${percent}%`; bar.setAttribute('aria-valuenow', String(percent));
      status.textContent = `Baking ${scene.name}… ${percent}% · frame ${i + 1} of ${total} · keep this tab in front.`;
    }
    await encoder.flush();
    if (failure) throw failure;
    muxer.finalize();
    void reader.cancel();
    (latest as VideoFrame | null)?.close();
    return { blob: new Blob([target.buffer], { type: 'video/mp4' }), ...size, durationS: total / BAKE_FPS };
  } finally {
    stream.forEach(s => s.getTracks().forEach(t => t.stop()));
    channel.close();
    cover.remove();
  }
}
