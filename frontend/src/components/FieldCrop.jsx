import { useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';

// Canvas drawing can't use CSS classes, so read the design tokens at draw time.
const TIER_TOKEN = { auto: '--success-solid', spot_check: '--warning-solid', review: '--danger-solid' };
const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/**
 * The document region a value was read from: the stored page render (Module 8), cropped to the given boxes plus context, drawn on a
 * canvas at device resolution, with each box outlined in its tier's intensity (dashed for a spot check, solid for review).
 * `boxes` are page fractions, one per printed line, and must come from the server's evidence for this result (never from a template's
 * default positions). `minFrac` = [width, height] of the page the crop shows at least, so tight word boxes keep their surroundings.
 * `mode="page"` draws the whole page instead, as a locator for where the field sits.
 */
export function FieldCrop({ src, boxes, tier, mode = 'crop', className, contextFrac = 0.35, minFrac }) {
  const key = JSON.stringify([boxes, minFrac]); // redraw when the boxes change, not on every render
  const wrapRef = useRef(null);
  const canvasRef = useRef(null);
  const [img, setImg] = useState(null);
  const [failed, setFailed] = useState(false);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    setImg(null);
    setFailed(false);
    const image = new Image();
    image.onload = () => setImg(image);
    image.onerror = () => setFailed(true);
    image.src = src;
  }, [src]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !img || !width || !boxes?.length) return;
    const x1 = Math.min(...boxes.map((b) => b[0]));
    const y1 = Math.min(...boxes.map((b) => b[1]));
    const x2 = Math.max(...boxes.map((b) => b[2]));
    const y2 = Math.max(...boxes.map((b) => b[3]));
    const W = img.naturalWidth;
    const H = img.naturalHeight;
    let sx, sy, sw, sh;
    if (mode === 'page') {
      [sx, sy, sw, sh] = [0, 0, W, H];
    } else {
      const bw = (x2 - x1) * W;
      const bh = (y2 - y1) * H;
      const padX = Math.max(bw * contextFrac, 24);
      const padY = Math.max(bh * 1.4, 28);
      sw = Math.min(W, Math.max(bw + 2 * padX, (minFrac?.[0] ?? 0) * W));
      sh = Math.min(H, Math.max(bh + 2 * padY, (minFrac?.[1] ?? 0) * H));
      // centred across; a form prints a field's caption above its value, so more of the extra height goes above
      sx = Math.min(W - sw, Math.max(0, x1 * W + bw / 2 - sw / 2));
      sy = Math.min(H - sh, Math.max(0, y1 * H - (sh - bh) * 0.6));
    }
    const dpr = window.devicePixelRatio || 1;
    const cssW = width;
    const cssH = Math.round((cssW * sh) / sw);
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    canvas.style.width = `${cssW}px`;
    canvas.style.height = `${cssH}px`;
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, sx, sy, sw, sh, 0, 0, cssW, cssH);

    const k = cssW / sw;
    const onCanvas = ([bx0, by0, bx1, by1]) => [(bx0 * W - sx) * k, (by0 * H - sy) * k, (bx1 - bx0) * W * k, (by1 - by0) * H * k];
    const stroke = token(TIER_TOKEN[tier] ?? '--foreground');
    if (mode === 'page') {
      // dim everything but the field
      ctx.fillStyle = 'rgba(17,24,39,0.45)';
      ctx.fillRect(0, 0, cssW, cssH);
      for (const box of boxes) ctx.drawImage(img, box[0] * W, box[1] * H, (box[2] - box[0]) * W, (box[3] - box[1]) * H, ...onCanvas(box));
    }
    ctx.lineWidth = mode === 'page' ? 1.5 : 2;
    const gap = mode === 'page' ? 0 : 3; // keep the outline clear of the glyphs: a word box hugs them
    for (const box of boxes) {
      const [bx, by, bw, bh] = onCanvas(box);
      const [rx, ry, rw, rh] = [bx - gap, by - gap, bw + 2 * gap, bh + 2 * gap];
      ctx.strokeStyle = token('--surface');
      ctx.strokeRect(rx - 2, ry - 2, rw + 4, rh + 4);
      ctx.strokeStyle = stroke;
      ctx.setLineDash(tier === 'spot_check' ? [6, 4] : []);
      ctx.strokeRect(rx - 1, ry - 1, rw + 2, rh + 2);
      ctx.setLineDash([]);
    }
  }, [img, width, key, tier, mode, contextFrac]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div ref={wrapRef} className={cn('relative w-full', className)}>
      {failed ? (
        <div className="grid h-32 place-items-center text-xs text-foreground-subtle">No page image was saved for this document</div>
      ) : (
        <canvas ref={canvasRef} className={cn('block w-full', !img && 'h-32 bg-surface-sunken')} />
      )}
    </div>
  );
}
