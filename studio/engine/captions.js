// Captions: one word at a time, centred at 58 % of the frame height, white with a dark outline and a soft shadow,
// no box. Landscape (long-form): the shot's whole line as a subtitle near the bottom (captionLine, drawSubtitle). Pure timing (captionWord, captionText) plus drawCaption(ctx, word), which paints onto a 2D canvas laid
// over the 3D view. No DOM access at import time.
import { INK } from "./core.js";

export const CAPTION = { y: 0.58, size: 70, fill: "#FFFFFF", outline: INK, stroke: 10, maxWidth: 0.9 };

// The word whose [s, e) holds t. Inside a beat a pause keeps the previous word until the next one starts;
// before a beat's first word, and outside every beat, there is no caption.
export function captionWord(timeline, t) {
  const beats = (timeline && timeline.beats) || [];
  const b = beats.find((x) => t >= x.start && t < x.end);
  if (!b) return "";
  let word = "";
  for (const w of b.words || []) {
    if (w.s > t) break;
    word = w.w;
  }
  return word;
}

// What is shown: trailing commas and full stops go ("code." -> "code"); ? and ! stay, inner commas (1,000) stay.
export const captionText = (w) => String(w || "").replace(/[.,;:]+$/u, "");

// Paints the word on a canvas the size of the frame (ctx already scaled to 1080 x 1920 design pixels).
export function drawCaption(ctx, word, W = 1080, H = 1920) {
  ctx.clearRect(0, 0, W, H);
  const text = captionText(word);
  if (!text) return;
  let size = CAPTION.size;
  ctx.font = `700 ${size}px Fredoka`;
  const wide = ctx.measureText(text).width;
  if (wide > W * CAPTION.maxWidth) size = Math.floor((size * W * CAPTION.maxWidth) / wide);
  ctx.font = `700 ${size}px Fredoka`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  ctx.miterLimit = 2;
  const x = W / 2, y = H * CAPTION.y;
  // the outline is drawn twice as wide as `stroke` because half of a stroke falls inside the glyph
  ctx.save();
  ctx.shadowColor = "rgba(10, 6, 30, 0.55)";
  ctx.shadowBlur = 16;
  ctx.shadowOffsetY = 6;
  ctx.strokeStyle = CAPTION.outline;
  ctx.lineWidth = CAPTION.stroke * 2;
  ctx.strokeText(text, x, y);
  ctx.restore();
  ctx.fillStyle = CAPTION.fill;
  ctx.fillText(text, x, y);
}

// Long-form subtitles: the shot's whole line, from its first word until the shot ends ("" outside every shot).
export const SUBTITLE = { y: 0.87, size: 54, fill: "#FFFFFF", outline: INK, stroke: 7, maxWidth: 0.84 };
export function captionLine(timeline, t) {
  const beats = (timeline && timeline.beats) || [];
  const b = beats.find((x) => t >= x.start && t < x.end);
  if (!b || !(b.words || []).length || t < b.words[0].s) return "";
  return b.words.map((w) => w.w).join(" ");
}

export function drawSubtitle(ctx, line, W = 1920, H = 1080) {
  ctx.clearRect(0, 0, W, H);
  const text = String(line || "").trim();
  if (!text) return;
  let size = SUBTITLE.size;
  ctx.font = `600 ${size}px Fredoka`;
  const wide = ctx.measureText(text).width;
  if (wide > W * SUBTITLE.maxWidth) size = Math.floor((size * W * SUBTITLE.maxWidth) / wide);
  ctx.font = `600 ${size}px Fredoka`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  ctx.miterLimit = 2;
  const x = W / 2, y = H * SUBTITLE.y;
  ctx.save();
  ctx.shadowColor = "rgba(10, 6, 30, 0.5)";
  ctx.shadowBlur = 12;
  ctx.shadowOffsetY = 4;
  ctx.strokeStyle = SUBTITLE.outline;
  ctx.lineWidth = SUBTITLE.stroke * 2;
  ctx.strokeText(text, x, y);
  ctx.restore();
  ctx.fillStyle = SUBTITLE.fill;
  ctx.fillText(text, x, y);
}
