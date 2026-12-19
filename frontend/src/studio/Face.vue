<script setup lang="ts">
import { computed, ref, onMounted, watch } from "vue";
import geometry from "../../../backend/apps/studio/geometry.json";
import { proxy, type Layer, type Design } from "./types";
import {
  evalExpression,
  formatExprNumber,
  quantizeCanvasForMip,
  SAMPLE_EXPR_CONTEXT,
  SAMPLE_METRICS,
} from "./expr";

const props = withDefaults(
  defineProps<{
    design: Design;
    clock?: string;
    day?: string;
    selected?: string;
    mask?: boolean;
    dim?: boolean;
    aod?: boolean;
    editable?: boolean;
    pin?: number[];
    mipColors?: 64 | 16;
    mipDither?: boolean;
    canvasSize?: number;
    freezeAnimation?: boolean;
  }>(),
  { clock: "08:08", day: "28", mask: true, mipDither: true, freezeAnimation: false },
);
const emit = defineEmits<{
  select: [string];
  move: [string, number[]];
  point: [number[], string];
}>();
const canvas = ref<HTMLCanvasElement>();
type GeometryProfile = {
  target: string;
  width: number;
  height: number;
  radius: number;
};
const GARMIN_PROFILE: GeometryProfile = {
  target: "garmin-round-454",
  width: 454,
  height: 454,
  radius: 0.5,
};
const platform = computed<"apple" | "wearos" | "garmin" | "huawei">(() =>
  props.design.target.startsWith("apple")
    ? "apple"
    : props.design.target.startsWith("wearos")
      ? "wearos"
      : props.design.target.startsWith("garmin")
        ? "garmin"
        : "huawei",
);
const profile = computed<GeometryProfile>(() => {
  const map = geometry as unknown as Partial<
    Record<"apple" | "wearos" | "garmin" | "huawei", GeometryProfile>
  >;
  if (platform.value === "garmin") return map.garmin ?? GARMIN_PROFILE;
  return map[platform.value]!;
});
const backingWidth = computed(() => props.canvasSize ?? profile.value.width * 2);
const backingHeight = computed(() =>
  props.canvasSize
    ? Math.round((props.canvasSize * profile.value.height) / profile.value.width)
    : profile.value.height * 2,
);
const unavailable = ref(false);
const cache = new Map<string, Promise<HTMLImageElement>>();
const COMPLICATION_LABELS: Record<string, string> = {
  BATTERY: "BAT 85%",
  STEP_COUNT: "6420",
  HEART_RATE: "72 BPM",
  DATE: "28",
  NEXT_EVENT: "EVENT",
  WEATHER: "22°C",
  EMPTY: "--",
};
function picture(src: string) {
  if (!cache.has(src))
    cache.set(
      src,
      new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => {
          cache.delete(src);
          reject();
        };
        img.src = src;
      }),
    );
  return cache.get(src)!;
}
function parseClock(clock: string) {
  const parts = clock.split(":");
  const hh = /^\d+$/.test(parts[0] || "") ? Number(parts[0]) : 8;
  const mm = /^\d+$/.test(parts[1] || "") ? Number(parts[1]) : 8;
  const ss = /^\d+$/.test(parts[2] || "") ? Number(parts[2]) : 0;
  return { hh, mm, ss };
}
function parseDay(day: string) {
  const tail = day.split("-").pop() || "28";
  const digits = tail.replace(/\D+/g, "");
  return digits ? Number(digits) : 28;
}
function exprContext() {
  const { hh, mm, ss } = parseClock(props.clock);
  return {
    ...SAMPLE_EXPR_CONTEXT,
    hour: hh,
    minute: mm,
    second: ss,
    day: parseDay(props.day),
  };
}
function formatTime(clock: string, fmt?: string) {
  const { hh, mm, ss } = parseClock(clock);
  const p = (n: number) => String(n).padStart(2, "0");
  if (fmt === "HH:mm:ss") return `${p(hh)}:${p(mm)}:${p(ss)}`;
  if (fmt === "hh:mm") return `${p(hh % 12 || 12)}:${p(mm)}`;
  return `${p(hh)}:${p(mm)}`;
}
function formatDate(day: string, fmt?: string) {
  if (fmt === "MM-dd") return day.includes("-") ? day : "08-" + day;
  if (fmt === "EEE dd") return "MON " + day;
  return day;
}
function metricText(l: Layer) {
  const entry =
    SAMPLE_METRICS[l.binding || "battery_pct"] ?? SAMPLE_METRICS.battery_pct;
  let raw = entry.raw;
  if (l.expression) {
    try {
      raw = formatExprNumber(evalExpression(l.expression, exprContext()));
    } catch {
      raw = entry.raw;
    }
  }
  const tpl = l.template || entry.tpl;
  return tpl.includes("{value}") ? tpl.replace(/\{value\}/g, raw) : tpl;
}
function layerText(l: Layer) {
  if (l.type === "time") {
    const fmt = props.aod && l.format === "HH:mm:ss" ? "HH:mm" : l.format;
    return formatTime(props.clock, fmt);
  }
  if (l.type === "date") return formatDate(props.day, l.format);
  if (l.type === "metric") return metricText(l);
  return "";
}
function size(l: Layer) {
  if (l.size !== undefined) return l.size;
  if (l.type === "image") return 1;
  if (l.type === "animation") return 0.3;
  if (l.type === "complication") return 0.18;
  if (l.type === "time") return 0.17;
  return 0.07;
}
function rect(l: Layer) {
  const { width: w, height: h } = profile.value;
  const x = l.anchor[0] * w,
    y = l.anchor[1] * h;
  if (l.type === "hand") {
    const reach = Math.max(12, (l.length ?? 0.3) * w);
    return { x: x - reach, y: y - reach, w: reach * 2, h: reach * 2 };
  }
  if (l.type === "arc") {
    const reach = Math.max(
      12,
      ((l.radius ?? 0.45) + (l.stroke ?? 0.025) / 2) * w,
    );
    return { x: x - reach, y: y - reach, w: reach * 2, h: reach * 2 };
  }
  const s = size(l) * w;
  if (l.type === "image" || l.type === "animation" || l.type === "complication") {
    const b = size(l) * h;
    return { x: x - s / 2, y: y - b / 2, w: s, h: b };
  }
  let wMult = 1.37;
  if (l.type === "time") {
    const fmt = props.aod && l.format === "HH:mm:ss" ? "HH:mm" : l.format;
    wMult = fmt === "HH:mm:ss" ? 4.5 : 3.04;
  } else if (l.type === "date") {
    wMult = l.format === "dd" ? 1.37 : l.format === "MM-dd" ? 2.9 : 3.5;
  } else if (l.type === "metric") {
    wMult = Math.max(1.37, metricText(l).length * 0.62);
  }
  const a = s * wMult,
    b = s * 1.12;
  return { x: x - a / 2, y: y - b / 2, w: a, h: b };
}
function dimHex(hex: string, factor = 0.65) {
  const m = /^#([a-fA-F0-9]{2})([a-fA-F0-9]{2})([a-fA-F0-9]{2})$/.exec(hex);
  if (!m) return hex;
  return (
    "#" +
    [1, 2, 3]
      .map((idx) => {
        const v = parseInt(m[idx], 16);
        return (v ? Math.max(1, Math.round(v * factor)) : 0)
          .toString(16)
          .padStart(2, "0");
      })
      .join("")
  );
}
function aodPaint(l: Layer) {
  const base = l.color || "#FFFFFF";
  if (!props.aod || props.mipColors) return { color: base, outline: false };
  const style = l.aodStyle || "keep";
  if (style === "keep") return { color: l.aodColor || base, outline: false };
  const chosen = l.aodColor || props.design.aod?.dimColor || "#8A8A8A";
  if (style === "dim") return { color: dimHex(chosen, 0.65), outline: false };
  return { color: chosen, outline: true };
}
function isVisibleInMode(l: Layer) {
  if (!props.aod) return true;
  if (l.type === "hand" && l.unit === "second") return false;
  if (props.mipColors) return true;
  if (l.type === "animation") return false;
  if (props.design.aod?.enabled === false) return false;
  return l.aodVisible === true && l.aodStyle !== "hide";
}
function animationFrameAsset(l: Layer): string | undefined {
  const frames = l.frames || [];
  if (!frames.length) return undefined;
  if (props.freezeAnimation || (props.aod && props.mipColors)) return frames[0];
  const { ss } = parseClock(props.clock);
  const fps = l.fps ?? 4;
  const idx = (ss * fps) % frames.length;
  return frames[idx];
}
function drawComplication(
  ctx: CanvasRenderingContext2D,
  l: Layer,
  color: string,
  outline: boolean,
) {
  const b = rect(l);
  const radius = Math.max(4, Math.min(b.w, b.h) * 0.28);
  const isAmbient = Boolean(props.aod && !props.mipColors);
  ctx.save();
  ctx.beginPath();
  ctx.roundRect(b.x, b.y, b.w, b.h, radius);
  if (outline || isAmbient) {
    ctx.fillStyle = "#000000";
    ctx.fill();
    ctx.lineWidth = Math.max(1, b.w * 0.03);
    ctx.strokeStyle = color;
    ctx.stroke();
  } else {
    ctx.fillStyle = l.backgroundColor || "#1F2937";
    ctx.fill();
    ctx.lineWidth = 1.25;
    ctx.strokeStyle = color;
    ctx.stroke();
  }
  const label =
    l.label ||
    (l.defaultProvider ? COMPLICATION_LABELS[l.defaultProvider] : undefined) ||
    (l.slotType || "SHORT_TEXT").slice(0, 6);
  const px = Math.max(8, Math.round(b.h * 0.24));
  ctx.font = `600 ${px}px system-ui, -apple-system, sans-serif`;
  ctx.fillStyle = color;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(label, b.x + b.w / 2, b.y + b.h / 2, Math.max(12, b.w - 8));
  ctx.restore();
}
function digits(
  ctx: CanvasRenderingContext2D,
  l: Layer,
  color: string,
  outline: boolean,
) {
  const { width: w, height: h } = profile.value;
  const s = size(l) * w;
  const value = layerText(l);
  if (value && /^[0-9:]+$/.test(value)) {
    let halfW: number;
    if (value.length === 5) halfW = 1.46;
    else if (value.length === 2) halfW = 0.625;
    else {
      let totalW = -0.19;
      for (const ch of value) totalW += ch === ":" ? 0.31 : 0.72;
      halfW = Math.max(0.31, totalW / 2);
    }
    let x = l.anchor[0] * w - s * halfW;
    const y = l.anchor[1] * h - s / 2;
    const stroke = Math.max(1, s * 0.096);
    ctx.lineCap = l.font === "square" ? "butt" : "round";
    for (const c of value) {
      if (c === ":") {
        ctx.fillStyle = color;
        for (const offset of [0.33, 0.67]) {
          ctx.beginPath();
          ctx.arc(x + s * 0.065, y + s * offset, stroke / 2, 0, Math.PI * 2);
          ctx.fill();
        }
        x += s * 0.31;
        continue;
      }
      for (const i of geometry.digits[Number(c)]) {
        const [a, b, c1, d] = geometry.strokes[Number(i)];
        ctx.lineWidth = stroke;
        ctx.strokeStyle = color;
        ctx.beginPath();
        ctx.moveTo(x + a * s, y + b * s);
        ctx.lineTo(x + c1 * s, y + d * s);
        ctx.stroke();
        if (outline && stroke >= 3) {
          ctx.lineWidth = Math.max(1, stroke - 2);
          ctx.strokeStyle = "#000000";
          ctx.beginPath();
          ctx.moveTo(x + a * s, y + b * s);
          ctx.lineTo(x + c1 * s, y + d * s);
          ctx.stroke();
        }
      }
      x += 0.72 * s;
    }
    return;
  }
  const cx = l.anchor[0] * w,
    cy = l.anchor[1] * h;
  const px = Math.max(8, Math.round(s * 0.85));
  const family =
    l.font === "square"
      ? "'SF Mono', ui-monospace, Menlo, monospace"
      : "system-ui, -apple-system, sans-serif";
  ctx.font = `${l.font === "square" ? 600 : 500} ${px}px ${family}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  if (outline) {
    ctx.lineWidth = Math.max(1.5, s * 0.06);
    ctx.strokeStyle = color;
    ctx.fillStyle = "#000000";
    ctx.strokeText(value, cx, cy);
    ctx.fillText(value, cx, cy);
  } else {
    ctx.fillStyle = color;
    ctx.fillText(value, cx, cy);
  }
}
function handAngleRad(l: Layer) {
  const { hh, mm, ss } = parseClock(props.clock);
  const unit = l.unit || "hour";
  const deg =
    unit === "hour"
      ? ((hh % 12) + mm / 60) * 30
      : unit === "minute"
        ? (mm + ss / 60) * 6
        : ss * 6;
  return ((deg - 90) * Math.PI) / 180;
}
function drawHand(
  ctx: CanvasRenderingContext2D,
  l: Layer,
  color: string,
  outline: boolean,
) {
  const { width: w, height: h } = profile.value;
  const rad = handAngleRad(l);
  const cx = l.anchor[0] * w,
    cy = l.anchor[1] * h;
  const len = (l.length ?? 0.3) * w;
  const halfW = Math.max(1, ((l.width ?? 0.02) * w) / 2);
  const nx = -Math.sin(rad) * halfW,
    ny = Math.cos(rad) * halfW;
  const ex = cx + len * Math.cos(rad),
    ey = cy + len * Math.sin(rad);
  ctx.beginPath();
  ctx.moveTo(cx - nx, cy - ny);
  ctx.lineTo(ex - nx * 0.65, ey - ny * 0.65);
  ctx.lineTo(ex + nx * 0.65, ey + ny * 0.65);
  ctx.lineTo(cx + nx, cy + ny);
  ctx.closePath();
  if (outline) {
    ctx.fillStyle = "#000000";
    ctx.fill();
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = color;
    ctx.stroke();
  } else {
    ctx.fillStyle = color;
    ctx.fill();
  }
  const pivotR = (l.pivotRadius ?? 0) * w;
  if (pivotR > 0) {
    ctx.beginPath();
    ctx.arc(cx, cy, pivotR, 0, Math.PI * 2);
    if (outline) {
      ctx.fillStyle = "#000000";
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = color;
      ctx.stroke();
    } else {
      ctx.fillStyle = color;
      ctx.fill();
    }
  }
}
function strokeArc(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  r: number,
  startDeg: number,
  sweepDeg: number,
  color: string,
  lineWidth: number,
) {
  if (!sweepDeg || r <= 0) return;
  const startRad = ((startDeg - 90) * Math.PI) / 180;
  const endRad = ((startDeg + sweepDeg - 90) * Math.PI) / 180;
  ctx.beginPath();
  ctx.arc(cx, cy, r, startRad, endRad, sweepDeg < 0);
  ctx.lineWidth = lineWidth;
  ctx.lineCap = "round";
  ctx.strokeStyle = color;
  ctx.stroke();
}
function drawArc(
  ctx: CanvasRenderingContext2D,
  l: Layer,
  color: string,
  outline: boolean,
) {
  const { width: w, height: h } = profile.value;
  const cx = l.anchor[0] * w,
    cy = l.anchor[1] * h;
  const r = (l.radius ?? 0.45) * w;
  const strokePx = Math.max(1, (l.stroke ?? 0.025) * w);
  const start = l.startAngle ?? -135;
  const sweep = l.sweepAngle ?? 270;
  if (!outline && l.trackColor) {
    const track =
      props.aod && !props.mipColors && l.aodStyle === "dim"
        ? dimHex(l.trackColor, 0.65)
        : l.trackColor;
    strokeArc(ctx, cx, cy, r, start, sweep, track, strokePx);
  }
  const entry =
    SAMPLE_METRICS[l.binding || "battery_pct"] ?? SAMPLE_METRICS.battery_pct;
  let val = entry.val;
  if (l.expression) {
    try {
      val = evalExpression(l.expression, exprContext());
    } catch {
      val = entry.val;
    }
  }
  const goal = l.goal && l.goal >= 1 ? l.goal : entry.goal;
  const ratio = Math.max(0, Math.min(1, val / goal));
  const fgWidth = outline ? Math.max(1.5, strokePx / 3) : strokePx;
  strokeArc(ctx, cx, cy, r, start, sweep * ratio, color, fgWidth);
}
function drawBitmapLayer(
  ctx: CanvasRenderingContext2D,
  l: Layer,
  img: HTMLImageElement,
  isAodBlackout: boolean,
) {
  const b = rect(l),
    [left, top, cw, ch] = l.crop || [0, 0, 1, 1];
  const width = cw * img.width,
    height = ch * img.height;
  ctx.save();
  if (isAodBlackout && l.aodStyle === "dim") ctx.globalAlpha = 0.6;
  const fit = l.fit || (l.type === "animation" ? "contain" : "cover");
  if (fit === "contain") {
    const scale = Math.min(b.w / width, b.h / height);
    const dw = width * scale,
      dh = height * scale;
    ctx.drawImage(
      img,
      left * img.width,
      top * img.height,
      width,
      height,
      b.x + (b.w - dw) / 2,
      b.y + (b.h - dh) / 2,
      dw,
      dh,
    );
  } else {
    const scale = Math.max(b.w / width, b.h / height);
    ctx.drawImage(
      img,
      left * img.width + (width - b.w / scale) / 2,
      top * img.height + (height - b.h / scale) / 2,
      b.w / scale,
      b.h / scale,
      b.x,
      b.y,
      b.w,
      b.h,
    );
  }
  ctx.restore();
}
let generation = 0;
async function paint() {
  const current = ++generation;
  const el = canvas.value;
  if (!el) return;
  const { width: w, height: h, radius } = profile.value;
  const ctx = el.getContext("2d")!;
  const layers = props.design.layers;
  const isAodBlackout = Boolean(props.aod && !props.mipColors);

  const layerAssetIds = new Map<string, string>();
  const urls: string[] = [];
  if (!isAodBlackout) {
    urls.push(
      "/api/v1/themes/" + platform.value + "/" + (props.design.theme || "tide"),
    );
  }
  for (const l of layers) {
    if (!isVisibleInMode(l)) continue;
    if (l.type === "image" && l.asset) {
      layerAssetIds.set(l.id, l.asset);
      urls.push(proxy(l.asset));
    } else if (l.type === "animation") {
      const frameId = animationFrameAsset(l);
      if (frameId) {
        layerAssetIds.set(l.id, frameId);
        urls.push(proxy(frameId));
      }
    }
  }
  const loaded = await Promise.all(
    urls.map((url) => picture(url).catch(() => null)),
  );
  if (current !== generation) return;
  unavailable.value = loaded.some((i) => !i);

  const scaleX = el.width / w;
  const scaleY = el.height / h;
  ctx.resetTransform();
  ctx.clearRect(0, 0, el.width, el.height);
  ctx.save();
  ctx.scale(scaleX, scaleY);
  if (props.mask) {
    ctx.beginPath();
    ctx.roundRect(0, 0, w, h, w * radius);
    ctx.clip();
  }
  let imgIndex = 0;
  if (isAodBlackout) {
    ctx.fillStyle = "#000000";
    ctx.fillRect(0, 0, w, h);
  } else {
    const bg = loaded[imgIndex++];
    if (bg) ctx.drawImage(bg, 0, 0, w, h);
  }
  for (const l of layers) {
    if (!isVisibleInMode(l)) continue;
    if (l.type === "image") {
      const img = l.asset ? loaded[imgIndex++] : null;
      if (!img) continue;
      drawBitmapLayer(ctx, l, img, isAodBlackout);
      continue;
    }
    if (l.type === "animation") {
      const hasFrame = layerAssetIds.has(l.id);
      const img = hasFrame ? loaded[imgIndex++] : null;
      if (img) {
        drawBitmapLayer(ctx, l, img, isAodBlackout);
      } else {
        const b = rect(l);
        ctx.save();
        ctx.strokeStyle = "#78deff";
        ctx.setLineDash([4, 3]);
        ctx.strokeRect(b.x, b.y, b.w, b.h);
        ctx.restore();
      }
      continue;
    }
    const { color, outline } = aodPaint(l);
    if (l.type === "hand") drawHand(ctx, l, color, outline);
    else if (l.type === "arc") drawArc(ctx, l, color, outline);
    else if (l.type === "complication") drawComplication(ctx, l, color, outline);
    else digits(ctx, l, color, outline);
  }
  ctx.restore();

  if (props.mipColors) {
    ctx.resetTransform();
    quantizeCanvasForMip(
      ctx,
      props.mipColors,
      props.mipDither ?? true,
      el.width,
      el.height,
    );
  }

  ctx.save();
  ctx.scale(scaleX, scaleY);
  if (props.mask) {
    ctx.beginPath();
    ctx.roundRect(0, 0, w, h, w * radius);
    ctx.clip();
  }
  const active = layers.find((l) => l.id === props.selected);
  if (active && isVisibleInMode(active)) {
    const b = rect(active);
    ctx.strokeStyle = "#78deff";
    ctx.setLineDash([5, 4]);
    ctx.lineWidth = 1.5;
    ctx.strokeRect(b.x - 4, b.y - 4, b.w + 8, b.h + 8);
  }
  if (props.pin) {
    ctx.beginPath();
    ctx.arc(props.pin[0] * w, props.pin[1] * h, 8, 0, Math.PI * 2);
    ctx.fillStyle = "#ffab3d";
    ctx.fill();
  }
  ctx.restore();
}
watch(props, paint, { deep: true, flush: "post" });
onMounted(paint);
function pos(e: PointerEvent) {
  const r = canvas.value!.getBoundingClientRect();
  return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height].map(
    (n) => Math.max(0, Math.min(1, n)),
  );
}
function hit(l: Layer, x: number, y: number) {
  if (!isVisibleInMode(l)) return false;
  const { width: w, height: h } = profile.value;
  const r = rect(l);
  if (x < r.x || x > r.x + r.w || y < r.y || y > r.y + r.h) return false;
  if (l.type === "arc") {
    const cx = l.anchor[0] * w,
      cy = l.anchor[1] * h;
    const radiusPx = (l.radius ?? 0.45) * w;
    const tol = Math.max(((l.stroke ?? 0.025) * w) / 2 + 8, 14);
    return Math.abs(Math.hypot(x - cx, y - cy) - radiusPx) <= tol;
  }
  if (l.type === "hand") {
    const cx = l.anchor[0] * w,
      cy = l.anchor[1] * h;
    const rad = handAngleRad(l);
    const len = (l.length ?? 0.3) * w;
    const ex = cx + len * Math.cos(rad),
      ey = cy + len * Math.sin(rad);
    const dx = ex - cx,
      dy = ey - cy;
    const lenSq = dx * dx + dy * dy;
    const t = lenSq
      ? Math.max(0, Math.min(1, ((x - cx) * dx + (y - cy) * dy) / lenSq))
      : 0;
    const dist = Math.hypot(x - (cx + t * dx), y - (cy + t * dy));
    const segTol = Math.max(((l.width ?? 0.02) * w) / 2 + 8, 12);
    const pivTol = Math.max((l.pivotRadius ?? 0) * w + 8, 10);
    return dist <= segTol || Math.hypot(x - cx, y - cy) <= pivTol;
  }
  return true;
}
let drag: { id: string; offset: number[] } | null = null;
function down(e: PointerEvent) {
  const p = pos(e),
    x = p[0] * profile.value.width,
    y = p[1] * profile.value.height;
  const l = [...props.design.layers].reverse().find((layer) => hit(layer, x, y));
  emit("point", p, l?.id || "$canvas");
  if (!props.editable || !l) return;
  emit("select", l.id);
  if (l.locked) return;
  canvas.value!.setPointerCapture(e.pointerId);
  drag = { id: l.id, offset: p.map((n, i) => l.anchor[i] - n) };
}
function move(e: PointerEvent) {
  if (!drag) return;
  const delta = drag.offset;
  emit(
    "move",
    drag.id,
    pos(e).map((n, i) =>
      Math.max(0, Math.min(1, Math.round((n + delta[i]) * 1000) / 1000)),
    ),
  );
}
</script>
<template>
  <div class="face">
    <canvas
      ref="canvas"
      :width="backingWidth"
      :height="backingHeight"
      :class="{ editable, dim }"
      @pointerdown="down"
      @pointermove="move"
      @pointerup="drag = null"
      @pointercancel="drag = null"
      @lostpointercapture="drag = null"
      aria-label="Watch face preview canvas"
    ></canvas
    ><small v-if="unavailable">Failed to load asset</small>
  </div>
</template>
<style scoped>
.face {
  width: 100%;
  margin: auto;
  line-height: 0;
}
.face canvas {
  width: 100%;
  height: auto;
}
.face small {
  line-height: 1.5;
  color: #ba4130;
}
.editable {
  cursor: move;
  touch-action: none;
}
.dim {
  filter: brightness(0.32);
}
</style>
