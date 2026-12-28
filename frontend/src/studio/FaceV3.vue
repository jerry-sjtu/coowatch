<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import {
  DEFAULT_SIMULATION,
  evalCondV3,
  evalExprV3,
  formatDateV3,
  formatTimeV3,
  resolveColorRef,
  resolveFontCss,
  resolvePalette,
  type CffV3Design,
  type CffV3Node,
  type SimulationState,
} from "./cffV3";
import { quantizeCanvasForMip } from "./expr";
import { proxy } from "./types";

const props = withDefaults(
  defineProps<{
    design: CffV3Design;
    simulation?: Partial<SimulationState>;
    selectedNodeId?: string;
    interactive?: boolean;
    compact?: boolean;
  }>(),
  {
    interactive: true,
    compact: false,
  },
);

const emit = defineEmits<{
  "select-node": [payload: { nodeId: string; nodeName: string; point: [number, number] }];
}>();

const canvasRef = ref<HTMLCanvasElement>();
const animTick = ref(0);
let rafHandle = 0;
let lastFrameTs = 0;

interface HitBox {
  id: string;
  name: string;
  x: number;
  y: number;
  w: number;
  h: number;
}
let hitBoxes: HitBox[] = [];

const sim = computed<SimulationState>(() => ({
  ...DEFAULT_SIMULATION,
  ...(props.simulation || {}),
}));

const canvasW = computed(() => props.design.canvas?.width || 450);
const canvasH = computed(() => props.design.canvas?.height || 450);
const isRound = computed(() => (props.design.canvas?.shape || "round") === "round");

// Image & tinted-SVG cache
const imgCache = new Map<string, HTMLImageElement>();
const svgTextCache = new Map<string, string>();
const inflight = new Set<string>();

function loadImg(url: string): HTMLImageElement | null {
  const cached = imgCache.get(url);
  if (cached) return cached;
  if (inflight.has(url)) return null;
  inflight.add(url);
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.onload = () => {
    inflight.delete(url);
    imgCache.set(url, img);
    paint();
  };
  img.onerror = () => {
    inflight.delete(url);
  };
  img.src = url;
  return null;
}

function loadTintedSvg(assetId: string, colorHex: string): HTMLImageElement | null {
  const cacheKey = `svg:${assetId}:${colorHex}`;
  const cached = imgCache.get(cacheKey);
  if (cached) return cached;
  const rawSvg = svgTextCache.get(assetId);
  if (rawSvg) {
    const colored = rawSvg.replace(/currentColor/g, colorHex);
    const dataUrl = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(colored);
    const img = new Image();
    img.onload = () => {
      imgCache.set(cacheKey, img);
      paint();
    };
    img.src = dataUrl;
    return null;
  }
  const fetchKey = `fetch-svg:${assetId}`;
  if (inflight.has(fetchKey)) return null;
  inflight.add(fetchKey);
  fetch(proxy(assetId))
    .then((r) => (r.ok ? r.text() : ""))
    .then((txt) => {
      inflight.delete(fetchKey);
      if (txt) {
        svgTextCache.set(assetId, txt);
        paint();
      }
    })
    .catch(() => {
      inflight.delete(fetchKey);
    });
  return null;
}

function exprCtx(): Record<string, number> {
  const s = sim.value;
  const parts = (s.clock || "16:56:37").split(":");
  const dayMatch = /(\d{1,2})$/.exec(s.date || "2026-01-07");
  return {
    battery_pct: s.battery_pct,
    steps: s.steps,
    heart_rate: s.heart_rate,
    calories: 320,
    weather_temp: s.weather_temp,
    body_battery: 78,
    notification_count: s.notification_count,
    bluetooth_connected: s.bluetooth_connected,
    alarm_count: s.alarm_count,
    dnd: 0,
    is_charging: 0,
    hour: Number(parts[0] ?? 16),
    minute: Number(parts[1] ?? 56),
    second: Number(parts[2] ?? 37),
    day: Number(dayMatch?.[1] ?? 7),
  };
}

function dimHex(hex: string, factor = 0.6): string {
  const m = /^#([a-fA-F0-9]{2})([a-fA-F0-9]{2})([a-fA-F0-9]{2})/.exec(hex);
  if (!m) return hex;
  return (
    "#" +
    [1, 2, 3]
      .map((i) => Math.max(0, Math.min(255, Math.round(parseInt(m[i], 16) * factor))).toString(16).padStart(2, "0"))
      .join("")
  );
}

function drawTintedImage(
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement,
  sx: number,
  sy: number,
  sw: number,
  sh: number,
  dx: number,
  dy: number,
  dw: number,
  dh: number,
  tintHex?: string,
) {
  if (!tintHex) {
    ctx.drawImage(img, sx, sy, sw, sh, dx, dy, dw, dh);
    return;
  }
  const off = document.createElement("canvas");
  off.width = Math.max(1, Math.round(dw));
  off.height = Math.max(1, Math.round(dh));
  const octx = off.getContext("2d");
  if (!octx) return;
  octx.drawImage(img, sx, sy, sw, sh, 0, 0, off.width, off.height);
  octx.globalCompositeOperation = "multiply";
  octx.fillStyle = tintHex;
  octx.fillRect(0, 0, off.width, off.height);
  octx.globalCompositeOperation = "destination-in";
  octx.drawImage(img, sx, sy, sw, sh, 0, 0, off.width, off.height);
  ctx.drawImage(off, dx, dy, dw, dh);
}

function paint() {
  const el = canvasRef.value;
  if (!el) return;
  const maybeCtx = el.getContext("2d");
  if (!maybeCtx) return;
  const ctx: CanvasRenderingContext2D = maybeCtx;

  const w = canvasW.value;
  const h = canvasH.value;
  const dpr = props.compact ? 1 : 2;
  if (el.width !== w * dpr || el.height !== h * dpr) {
    el.width = w * dpr;
    el.height = h * dpr;
  }

  const cff = props.design;
  const s = sim.value;
  const aod = Boolean(s.aod && !s.mipColors);
  const aodEnabled = cff.aod?.enabled !== false;
  const palette = resolvePalette(cff, s.palette || undefined);
  const aodDim = resolveColorRef(cff.aod?.dimColor, palette, "#8A8A8A");
  const numCtx = exprCtx();

  hitBoxes = [];
  ctx.resetTransform();
  ctx.clearRect(0, 0, el.width, el.height);
  ctx.save();
  ctx.scale(dpr, dpr);

  // Watch clip shape
  ctx.beginPath();
  if (isRound.value) {
    ctx.arc(w / 2, h / 2, w / 2, 0, Math.PI * 2);
  } else {
    ctx.roundRect(0, 0, w, h, w * 0.21);
  }
  ctx.clip();

  // Background
  if (aod) {
    ctx.fillStyle = "#000000";
    ctx.fillRect(0, 0, w, h);
  } else {
    const bg = cff.background || { type: "solid", baseColor: "#000000" };
    if (bg.type === "linearGradient" && bg.colors?.length) {
      const grad = ctx.createLinearGradient(0, 0, 0, h);
      grad.addColorStop(0, resolveColorRef(bg.colors[0], palette, "#000000"));
      grad.addColorStop(1, resolveColorRef(bg.colors[bg.colors.length - 1], palette, "#111827"));
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, w, h);
    } else if (bg.type === "image" && bg.asset) {
      ctx.fillStyle = "#000000";
      ctx.fillRect(0, 0, w, h);
      const im = loadImg(proxy(bg.asset));
      if (im) ctx.drawImage(im, 0, 0, w, h);
    } else {
      ctx.fillStyle = resolveColorRef(bg.baseColor, palette, "#000000");
      ctx.fillRect(0, 0, w, h);
      if (bg.type === "pattern") {
        ctx.fillStyle = resolveColorRef(bg.patternColor, palette, "#082C15");
        const spacing = Math.max(2, bg.lineSpacing ?? 6);
        const thick = Math.max(1, bg.lineThickness ?? 2);
        if ((bg.pattern || "scanlines") === "scanlines") {
          for (let y = 0; y < h; y += spacing) {
            ctx.fillRect(0, y, w, thick);
          }
        } else if (bg.pattern === "grid") {
          for (let y = 0; y < h; y += spacing) ctx.fillRect(0, y, w, thick);
          for (let x = 0; x < w; x += spacing) ctx.fillRect(x, 0, thick, h);
        }
      }
    }
  }

  function aodPaint(node: CffV3Node, baseHex: string): { vis: boolean; color: string; outline: boolean } {
    if (!aod) return { vis: true, color: baseHex, outline: false };
    if (!aodEnabled) return { vis: false, color: baseHex, outline: false };
    const cfg = node.aod;
    if (!cfg) {
      const vis = ["time", "date", "hand", "group"].includes(node.type);
      return { vis, color: dimHex(baseHex, 0.55), outline: false };
    }
    if (cfg.visible === false || cfg.style === "hide") return { vis: false, color: baseHex, outline: false };
    const custom = cfg.color ? resolveColorRef(cfg.color, palette, "") : "";
    if (cfg.style === "keep") return { vis: true, color: custom || baseHex, outline: false };
    const chosen = custom || aodDim;
    if (cfg.style === "dim") return { vis: true, color: dimHex(chosen, 0.72), outline: false };
    return { vis: true, color: chosen, outline: true };
  }

  function metricText(node: CffV3Node): string {
    const b = node.binding || "battery_pct";
    let raw = "";
    if (node.expression) {
      try {
        raw = String(Math.round(evalExprV3(node.expression, numCtx)));
      } catch {
        raw = "0";
      }
    } else if (b === "sunrise") {
      raw = s.sunrise;
    } else if (b === "weather_condition") {
      raw = s.weather_condition;
    } else {
      raw = String(numCtx[b] ?? 0);
    }
    const defaults: Record<string, string> = {
      battery_pct: "{value}%",
      weather_temp: "{value}°",
      heart_rate: "{value} BPM",
    };
    const tpl = node.template || defaults[b] || "{value}";
    const out = tpl.includes("{value}") ? tpl.replace(/\{value\}/g, raw) : tpl;
    return node.uppercase ? out.toUpperCase() : out;
  }

  function drawNode(node: CffV3Node, ox: number, oy: number, parentOp: number) {
    if (!evalCondV3(node.when, numCtx)) return;
    let op = node.opacity ?? 1;
    if (node.opacityExpr) {
      try {
        op = Math.max(0, Math.min(1, evalExprV3(node.opacityExpr, numCtx)));
      } catch {
        op = 1;
      }
    }
    const effOp = Math.max(0, Math.min(1, parentOp * op));
    if (effOp <= 0.005) return;

    const nx = ox + (node.x ?? 0);
    const ny = oy + (node.y ?? 0);

    if (node.type === "group") {
      if (aod && node.aod?.visible === false) return;
      for (const child of node.children || []) {
        drawNode(child, nx, ny, effOp);
      }
      return;
    }

    if (node.type === "switch") {
      if (aod && node.aod?.visible === false) return;
      const b = node.binding || "weather_condition";
      const key = b === "weather_condition" ? s.weather_condition : String(numCtx[b] ?? "");
      const chosen = node.cases?.[key] || node.default;
      if (chosen) {
        drawNode(
          {
            ...chosen,
            x: chosen.x ?? 0,
            y: chosen.y ?? 0,
            w: chosen.w ?? node.w,
            h: chosen.h ?? node.h,
          },
          nx,
          ny,
          effOp,
        );
      }
      return;
    }

    ctx.save();
    ctx.globalAlpha = effOp;

    if (node.type === "text" || node.type === "time" || node.type === "date" || node.type === "metric") {
      const base = resolveColorRef(node.color, palette, "#FFFFFF");
      const { vis, color, outline } = aodPaint(node, base);
      if (!vis) {
        ctx.restore();
        return;
      }
      let txt = "";
      if (node.type === "text") txt = node.uppercase ? (node.text || "").toUpperCase() : node.text || "";
      else if (node.type === "time") txt = formatTimeV3(s.clock, node.format || "HH:mm", aod);
      else if (node.type === "date") txt = formatDateV3(s.date, node.format || "MMM d", Boolean(node.uppercase));
      else txt = metricText(node);
      if (!txt) {
        ctx.restore();
        return;
      }
      const px = Math.max(9, Math.round((node.size ?? 0.07) * w));
      const { family, weight } = resolveFontCss(cff, node.font);
      ctx.font = `${node.weight ?? weight} ${px}px ${family}`;
      ctx.textAlign = node.align || "center";
      ctx.textBaseline = node.valign === "top" ? "top" : node.valign === "bottom" ? "bottom" : "middle";

      const tx = nx * w;
      const ty = ny * h;
      const metrics = ctx.measureText(txt);
      const tw = Math.max(18, metrics.width);
      const hx = ctx.textAlign === "right" ? tx - tw : ctx.textAlign === "left" ? tx : tx - tw / 2;
      hitBoxes.push({ id: node.id, name: node.name || node.id, x: hx - 4, y: ty - px * 0.6, w: tw + 8, h: px * 1.2 });

      if (!aod && node.glow?.radius) {
        ctx.shadowColor = resolveColorRef(node.glow.color, palette, color);
        ctx.shadowBlur = node.glow.radius * 2;
      }
      if (outline) {
        ctx.lineWidth = 2;
        ctx.strokeStyle = color;
        ctx.fillStyle = "#000000";
        ctx.strokeText(txt, tx, ty);
        ctx.fillText(txt, tx, ty);
      } else {
        ctx.fillStyle = color;
        ctx.fillText(txt, tx, ty);
      }
      ctx.restore();
      return;
    }

    if (node.type === "vector") {
      const strokeStr = typeof node.stroke === "string" ? node.stroke : undefined;
      const base = resolveColorRef(node.fill || strokeStr, palette, "#FFFFFF");
      const { vis, color, outline } = aodPaint(node, base);
      if (!vis) {
        ctx.restore();
        return;
      }
      if (node.svgAsset) {
        const tw = Math.max(8, (node.w ?? 0.08) * w);
        const th = Math.max(8, (node.h ?? 0.08) * h);
        const bx = nx * w - tw / 2;
        const by = ny * h - th / 2;
        hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx - 4, y: by - 4, w: tw + 8, h: th + 8 });
        const im = loadTintedSvg(node.svgAsset, color);
        if (im) ctx.drawImage(im, bx, by, tw, th);
        ctx.restore();
        return;
      }
      const sw = Math.max(1.2, (node.strokeWidth ?? 0.006) * w);
      const strokeCol = strokeStr ? resolveColorRef(strokeStr, palette, color) : outline ? color : null;
      const fillCol = node.fill && !outline ? resolveColorRef(node.fill, palette, color) : null;
      ctx.lineWidth = sw;
      ctx.lineCap = node.strokeCap || "square";

      if (node.shape === "line") {
        ctx.beginPath();
        ctx.moveTo((ox + (node.x1 ?? 0)) * w, (oy + (node.y1 ?? 0)) * h);
        ctx.lineTo((ox + (node.x2 ?? 0)) * w, (oy + (node.y2 ?? 0)) * h);
        ctx.strokeStyle = strokeCol || color;
        ctx.stroke();
      } else if (node.shape === "polyline" || node.shape === "polygon") {
        const pts = node.points || [];
        if (pts.length >= 2) {
          ctx.beginPath();
          ctx.moveTo((ox + pts[0][0]) * w, (oy + pts[0][1]) * h);
          for (let i = 1; i < pts.length; i++) {
            ctx.lineTo((ox + pts[i][0]) * w, (oy + pts[i][1]) * h);
          }
          if (node.shape === "polygon") ctx.closePath();
          if (fillCol && node.shape === "polygon") {
            ctx.fillStyle = fillCol;
            ctx.fill();
          }
          if (strokeCol || node.shape === "polyline") {
            ctx.strokeStyle = strokeCol || color;
            ctx.stroke();
          }
        }
      } else {
        const tw = (node.w ?? (node.r ?? 0.04) * 2) * w;
        const th = (node.h ?? (node.r ?? 0.04) * 2) * h;
        const bx = nx * w - tw / 2;
        const by = ny * h - th / 2;
        hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx, y: by, w: tw, h: th });
        ctx.beginPath();
        if (node.shape === "circle" || node.shape === "ellipse") {
          ctx.ellipse(nx * w, ny * h, tw / 2, th / 2, 0, 0, Math.PI * 2);
        } else if (node.shape === "roundRect") {
          ctx.roundRect(bx, by, tw, th, (node.rx ?? 0.015) * w);
        } else {
          ctx.rect(bx, by, tw, th);
        }
        if (fillCol) {
          ctx.fillStyle = fillCol;
          ctx.fill();
        }
        if (strokeCol) {
          ctx.strokeStyle = strokeCol;
          ctx.stroke();
        }
      }
      ctx.restore();
      return;
    }

    if (node.type === "progress") {
      const base = resolveColorRef(node.color, palette, "#18FF6D");
      const { vis, color, outline } = aodPaint(node, base);
      if (!vis) {
        ctx.restore();
        return;
      }
      const b = node.binding || "battery_pct";
      const val = node.expression ? evalExprV3(node.expression, numCtx) : Number(numCtx[b] ?? 50);
      const goal = node.goal || 100;
      const ratio = Math.max(0, Math.min(1, val / Math.max(1e-6, goal)));
      const trackCol = node.trackColor ? resolveColorRef(node.trackColor, palette, "#1F2937") : null;

      if (node.style === "arc") {
        const rPx = (node.radius ?? 0.44) * w;
        const stPx = Math.max(2, (typeof node.stroke === "number" ? node.stroke : 0.02) * w);
        const start = ((node.startAngle ?? -135) - 90) * (Math.PI / 180);
        const sweep = (node.sweepAngle ?? 270) * (Math.PI / 180);
        ctx.lineCap = "round";
        if (trackCol && !outline) {
          ctx.beginPath();
          ctx.arc(nx * w, ny * h, rPx, start, start + sweep, sweep < 0);
          ctx.lineWidth = stPx;
          ctx.strokeStyle = trackCol;
          ctx.stroke();
        }
        ctx.beginPath();
        ctx.arc(nx * w, ny * h, rPx, start, start + sweep * ratio, sweep < 0);
        ctx.lineWidth = outline ? Math.max(1.5, stPx / 3) : stPx;
        ctx.strokeStyle = color;
        ctx.stroke();
      } else if (node.style === "segments") {
        const bw = (node.w ?? 0.065) * w;
        const bh = (node.h ?? 0.036) * h;
        const bx = nx * w - bw / 2;
        const by = ny * h - bh / 2;
        hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx - 4, y: by - 4, w: bw + 8, h: bh + 8 });
        const capW = node.batteryCap ? Math.max(3, bh * 0.22) : 0;
        const bodyW = bw - capW;
        const pad = node.frameStroke ? 3 : 0;
        if (node.frameStroke) {
          ctx.strokeStyle = color;
          ctx.lineWidth = 2;
          ctx.strokeRect(bx, by, bodyW, bh);
          if (capW) {
            ctx.fillStyle = color;
            ctx.fillRect(bx + bodyW, by + bh * 0.25, capW, bh * 0.5);
          }
        }
        const segs = Math.max(2, node.segments ?? 4);
        const gap = (node.gap ?? 0.004) * w;
        const innerW = Math.max(2, bodyW - pad * 2);
        const innerH = Math.max(2, bh - pad * 2);
        const segW = Math.max(1, (innerW - gap * (segs - 1)) / segs);
        const lit = Math.round(ratio * segs);
        for (let k = 0; k < segs; k++) {
          const sx = bx + pad + k * (segW + gap);
          if (k < lit) {
            ctx.fillStyle = color;
            ctx.fillRect(sx, by + pad, segW, innerH);
          } else if (trackCol) {
            ctx.fillStyle = trackCol;
            ctx.fillRect(sx, by + pad, segW, innerH);
          }
        }
      } else {
        const bw = (node.w ?? 0.2) * w;
        const bh = (node.h ?? 0.03) * h;
        const bx = nx * w - bw / 2;
        const by = ny * h - bh / 2;
        hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx, y: by, w: bw, h: bh });
        if (trackCol) {
          ctx.fillStyle = trackCol;
          ctx.fillRect(bx, by, bw, bh);
        }
        ctx.fillStyle = color;
        ctx.fillRect(bx, by, bw * ratio, bh);
      }
      ctx.restore();
      return;
    }

    if (node.type === "sprite") {
      if (aod && node.aod?.visible !== true) {
        ctx.restore();
        return;
      }
      const tw = (node.w ?? 0.2) * w;
      const th = (node.h ?? 0.36) * h;
      const bx = nx * w - tw / 2;
      const by = ny * h - th / 2;
      hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx, y: by, w: tw, h: th });

      const fps = Math.max(1, node.fps ?? 6);
      const cols = Math.max(1, node.columns ?? 1);
      const rows = Math.max(1, node.rows ?? 1);
      const total = Math.max(1, node.frameCount ?? cols * rows);
      const fidx = Math.floor((animTick.value * fps) / 1000) % total;
      const tintHex = node.tint ? resolveColorRef(node.tint, palette, "") : undefined;

      if (node.asset) {
        const im = loadImg(proxy(node.asset));
        if (im) {
          const fw = im.width / cols;
          const fh = im.height / rows;
          const col = fidx % cols;
          const row = Math.floor(fidx / cols);
          const scale = Math.min(tw / fw, th / fh);
          const dw = fw * scale;
          const dh = fh * scale;
          drawTintedImage(
            ctx,
            im,
            col * fw,
            row * fh,
            fw,
            fh,
            bx + (tw - dw) / 2,
            by + (th - dh) / 2,
            dw,
            dh,
            tintHex,
          );
        }
      }
      ctx.restore();
      return;
    }

    if (node.type === "hand") {
      const base = resolveColorRef(node.color, palette, "#FFFFFF");
      const { vis, color, outline } = aodPaint(node, base);
      if (!vis) {
        ctx.restore();
        return;
      }
      const unit = node.unit || "minute";
      if (aod && unit === "second") {
        ctx.restore();
        return;
      }
      const hh = numCtx.hour % 12;
      const mm = numCtx.minute % 60;
      const ss = numCtx.second % 60;
      const deg =
        unit === "hour"
          ? (hh + mm / 60) * 30
          : unit === "minute"
            ? (mm + ss / 60) * 6
            : ss * 6;
      const rad = ((deg - 90) * Math.PI) / 180;
      const cx = nx * w;
      const cy = ny * h;
      const len = (node.length ?? (unit === "hour" ? 0.24 : unit === "minute" ? 0.36 : 0.4)) * w;
      const tail = len * 0.18;
      const hw = Math.max(2, (node.width ?? (unit === "hour" ? 0.022 : unit === "minute" ? 0.014 : 0.006)) * w);
      const pr = Math.max(3, (node.pivotRadius ?? 0.018) * w);

      const x0 = cx - Math.cos(rad) * tail;
      const y0 = cy - Math.sin(rad) * tail;
      const x1 = cx + Math.cos(rad) * len;
      const y1 = cy + Math.sin(rad) * len;
      const minX = Math.min(x0, x1) - hw;
      const minY = Math.min(y0, y1) - hw;
      hitBoxes.push({
        id: node.id,
        name: node.name || `${unit} hand`,
        x: minX,
        y: minY,
        w: Math.max(18, Math.abs(x1 - x0) + hw * 2),
        h: Math.max(18, Math.abs(y1 - y0) + hw * 2),
      });

      ctx.beginPath();
      ctx.moveTo(x0, y0);
      ctx.lineTo(x1, y1);
      ctx.lineCap = "round";
      ctx.lineWidth = outline ? Math.max(2, hw * 0.45) : hw;
      ctx.strokeStyle = color;
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(cx, cy, pr, 0, Math.PI * 2);
      if (outline) {
        ctx.fillStyle = "#000000";
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = color;
        ctx.stroke();
      } else {
        ctx.fillStyle = color;
        ctx.fill();
      }
      ctx.restore();
      return;
    }

    if (node.type === "complication") {
      const base = resolveColorRef(node.color, palette, "#94A3B8");
      const { vis, color } = aodPaint(node, base);
      if (!vis) {
        ctx.restore();
        return;
      }
      const tw = (node.w ?? 0.2) * w;
      const th = (node.h ?? 0.2) * h;
      const bx = nx * w - tw / 2;
      const by = ny * h - th / 2;
      hitBoxes.push({ id: node.id, name: node.name || node.label || node.id, x: bx, y: by, w: tw, h: th });
      ctx.beginPath();
      ctx.roundRect(bx, by, tw, th, Math.min(tw, th) * 0.5);
      ctx.fillStyle = resolveColorRef(node.backgroundColor, palette, "rgba(148,163,184,0.14)");
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = color;
      ctx.stroke();
      ctx.font = `600 ${Math.max(10, Math.round(th * 0.26))}px Inter, system-ui, sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = color;
      ctx.fillText(node.label || node.defaultProvider || "SLOT", nx * w, ny * h);
      ctx.restore();
      return;
    }

    if (node.type === "image" && node.asset) {
      const { vis } = aodPaint(node, "#FFFFFF");
      if (!vis) {
        ctx.restore();
        return;
      }
      const tw = (node.w ?? 0.5) * w;
      const th = (node.h ?? 0.5) * h;
      const bx = nx * w - tw / 2;
      const by = ny * h - th / 2;
      hitBoxes.push({ id: node.id, name: node.name || node.id, x: bx, y: by, w: tw, h: th });
      const im = loadImg(proxy(node.asset));
      if (im) {
        const tintHex = node.tint ? resolveColorRef(node.tint, palette, "") : undefined;
        drawTintedImage(ctx, im, 0, 0, im.width, im.height, bx, by, tw, th, tintHex);
      }
      ctx.restore();
      return;
    }

    ctx.restore();
  }

  for (const top of cff.nodes || []) {
    drawNode(top, 0, 0, 1);
  }
  ctx.restore();

  if (s.mipColors === 64 || s.mipColors === 16) {
    ctx.resetTransform();
    quantizeCanvasForMip(ctx, s.mipColors, true, el.width, el.height);
  }

  // Highlight selected node reticle (click-to-reference feedback)
  if (props.selectedNodeId) {
    const hb = hitBoxes.find((b) => b.id === props.selectedNodeId);
    if (hb) {
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.strokeStyle = "#38BDF8";
      ctx.lineWidth = 1.8;
      ctx.setLineDash([5, 3]);
      ctx.strokeRect(hb.x, hb.y, hb.w, hb.h);
      ctx.restore();
    }
  }
}

function handleClick(e: MouseEvent) {
  if (!props.interactive || !canvasRef.value) return;
  const rect = canvasRef.value.getBoundingClientRect();
  const nx = (e.clientX - rect.left) / rect.width;
  const ny = (e.clientY - rect.top) / rect.height;
  const px = nx * canvasW.value;
  const py = ny * canvasH.value;
  const hit = [...hitBoxes].reverse().find((b) => px >= b.x && px <= b.x + b.w && py >= b.y && py <= b.y + b.h);
  if (hit) {
    emit("select-node", {
      nodeId: hit.id,
      nodeName: hit.name,
      point: [Math.round(nx * 1000) / 1000, Math.round(ny * 1000) / 1000],
    });
  }
}

function startLoop() {
  const step = (ts: number) => {
    if (!lastFrameTs || ts - lastFrameTs >= 120) {
      animTick.value = ts;
      lastFrameTs = ts;
      paint();
    }
    rafHandle = requestAnimationFrame(step);
  };
  rafHandle = requestAnimationFrame(step);
}

watch(
  () => [props.design, props.simulation, props.selectedNodeId],
  () => paint(),
  { deep: true },
);

onMounted(() => {
  paint();
  startLoop();
});

onUnmounted(() => {
  cancelAnimationFrame(rafHandle);
});
</script>

<template>
  <div class="face-v3-shell" :class="{ round: isRound, compact, interactive }">
    <canvas
      ref="canvasRef"
      class="face-v3-canvas"
      aria-label="CFF v3 live watch face preview"
      @click="handleClick"
    ></canvas>
  </div>
</template>

<style scoped>
.face-v3-shell {
  position: relative;
  width: 100%;
  aspect-ratio: 1 / 1;
  border-radius: 22%;
  overflow: hidden;
  background: #020609;
  box-shadow:
    0 0 0 8px #181c22,
    0 0 0 11px #2c333d,
    0 18px 40px rgba(0, 0, 0, 0.35);
}
.face-v3-shell.round {
  border-radius: 50%;
}
.face-v3-shell.compact {
  box-shadow:
    0 0 0 4px #181c22,
    0 8px 20px rgba(0, 0, 0, 0.25);
}
.face-v3-canvas {
  display: block;
  width: 100%;
  height: 100%;
}
.face-v3-shell.interactive .face-v3-canvas {
  cursor: crosshair;
}
</style>
