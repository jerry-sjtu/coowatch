<script setup lang="ts">
import { computed, ref, onMounted, watch } from "vue";
import geometry from "../../../backend/apps/studio/geometry.json";
import { proxy, type Layer, type Design } from "./types";
const props = withDefaults(
  defineProps<{
    design: Design;
    clock?: string;
    day?: string;
    selected?: string;
    mask?: boolean;
    dim?: boolean;
    editable?: boolean;
    pin?: number[];
  }>(),
  { clock: "08:08", day: "28", mask: true },
);
const emit = defineEmits<{
  select: [string];
  move: [string, number[]];
  point: [number[], string];
}>();
const canvas = ref<HTMLCanvasElement>();
const platform = computed(() =>
  props.design.target.startsWith("apple") ? "apple" : "huawei",
);
const profile = computed(() => geometry[platform.value]);
const unavailable = ref(false);
const cache = new Map<string, Promise<HTMLImageElement>>();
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
function size(l: Layer) {
  return l.size ?? { image: 1, date: 0.07, time: 0.17 }[l.type];
}
function rect(l: Layer) {
  const { width: w, height: h } = profile.value;
  const x = l.anchor[0] * w,
    y = l.anchor[1] * h,
    s = size(l) * w;
  const a = l.type === "image" ? s : s * (l.type === "time" ? 3.04 : 1.37),
    b = l.type === "image" ? size(l) * h : s * 1.12;
  return { x: x - a / 2, y: y - b / 2, w: a, h: b };
}
function digits(ctx: CanvasRenderingContext2D, l: Layer) {
  const { width: w, height: h } = profile.value;
  const t = l.type === "time",
    s = size(l) * w;
  let x = l.anchor[0] * w - s * (t ? 1.46 : 0.625);
  const y = l.anchor[1] * h - s / 2;
  ctx.lineWidth = s * 0.096;
  ctx.strokeStyle = ctx.fillStyle = l.color!;
  ctx.lineCap = l.font === "square" ? "butt" : "round";
  for (const c of t ? props.clock : props.day) {
    if (c === ":") {
      for (const offset of [0.33, 0.67]) {
        ctx.beginPath();
        ctx.arc(
          x + s * 0.065,
          y + s * offset,
          ctx.lineWidth / 2,
          0,
          Math.PI * 2,
        );
        ctx.fill();
      }
      x += s * 0.31;
      continue;
    }
    for (const i of geometry.digits[Number(c)]) {
      const [a, b, c1, d] = geometry.strokes[Number(i)];
      ctx.beginPath();
      ctx.moveTo(x + a * s, y + b * s);
      ctx.lineTo(x + c1 * s, y + d * s);
      ctx.stroke();
    }
    x += 0.72 * s;
  }
}
let generation = 0;
async function paint() {
  const current = ++generation;
  const el = canvas.value;
  if (!el) return;
  const { width: w, height: h, radius } = profile.value;
  const ctx = el.getContext("2d")!;
  const layers = props.design.layers;
  const urls = [
    "/api/v1/themes/" + platform.value + "/" + (props.design.theme || "tide"),
    ...layers.filter((l) => l.type === "image").map((l) => proxy(l.asset!)),
  ];
  const loaded = await Promise.all(
    urls.map((url) => picture(url).catch(() => null)),
  );
  if (current !== generation) return;
  unavailable.value = loaded.some((i) => !i);
  ctx.resetTransform();
  ctx.clearRect(0, 0, el.width, el.height);
  ctx.save();
  ctx.scale(2, 2);
  if (props.mask) {
    ctx.beginPath();
    ctx.roundRect(0, 0, w, h, w * radius);
    ctx.clip();
  }
  if (loaded[0]) ctx.drawImage(loaded[0], 0, 0, w, h);
  let i = 1;
  for (const l of layers) {
    if (l.type !== "image") {
      digits(ctx, l);
      continue;
    }
    const img = loaded[i++];
    if (!img) continue;
    const b = rect(l),
      [left, top, cw, ch] = l.crop!;
    const width = cw * img.width,
      height = ch * img.height;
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
  const active = layers.find((l) => l.id === props.selected);
  if (active) {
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
let drag: { id: string; offset: number[] } | null = null;
function down(e: PointerEvent) {
  const p = pos(e),
    x = p[0] * profile.value.width,
    y = p[1] * profile.value.height;
  const l = [...props.design.layers].reverse().find((layer) => {
    const r = rect(layer);
    return x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;
  });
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
      :width="profile.width * 2"
      :height="profile.height * 2"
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
