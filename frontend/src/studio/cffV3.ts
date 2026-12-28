/**
 * CFF v3 (AI-Native Watchface Scene Graph) TypeScript types,
 * safe expression engine (with comparisons & ternary), and formatting helpers.
 */

export interface CffV3AodNode {
  visible?: boolean;
  style?: "keep" | "dim" | "outline" | "hide";
  color?: string;
}

export interface CffV3NodeBase {
  id: string;
  type: string;
  name?: string;
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  rotation?: number;
  opacity?: number;
  opacityExpr?: string;
  when?: string;
  aod?: CffV3AodNode;
  tapAction?: { kind: string; target: string };
}

export interface CffV3Node extends CffV3NodeBase {
  children?: CffV3Node[];
  shape?: "line" | "rect" | "roundRect" | "circle" | "ellipse" | "polyline" | "polygon" | "path" | "svg";
  x1?: number;
  y1?: number;
  x2?: number;
  y2?: number;
  r?: number;
  rx?: number;
  points?: [number, number][];
  d?: string;
  viewBox?: string;
  svgAsset?: string;
  svgInline?: string;
  fill?: string;
  stroke?: string | number;
  strokeWidth?: number;
  strokeCap?: "butt" | "round" | "square";
  text?: string;
  format?: string;
  font?: string;
  size?: number;
  color?: string;
  align?: "left" | "center" | "right";
  valign?: "top" | "middle" | "bottom";
  uppercase?: boolean;
  letterSpacing?: number;
  weight?: number;
  outline?: { color?: string; width?: number };
  glow?: { color?: string; radius?: number };
  binding?: string;
  template?: string;
  expression?: string;
  fallback?: string;
  style?: "arc" | "bar" | "segments";
  goal?: number;
  radius?: number;
  startAngle?: number;
  sweepAngle?: number;
  segments?: number;
  gap?: number;
  cornerRadius?: number;
  frameStroke?: boolean;
  batteryCap?: boolean;
  trackColor?: string;
  unit?: "hour" | "minute" | "second";
  length?: number;
  width?: number;
  pivotRadius?: number;
  asset?: string;
  frames?: string[];
  columns?: number;
  rows?: number;
  frameCount?: number;
  fps?: number;
  loop?: boolean;
  fit?: "cover" | "contain" | "fill";
  crop?: number[];
  tint?: string;
  cases?: Record<string, CffV3Node>;
  default?: CffV3Node;
  slotId?: number;
  slotType?: string;
  supportedTypes?: string[];
  defaultProvider?: string;
  backgroundColor?: string;
  label?: string;
}

export interface CffV3Design {
  schemaVersion: 3;
  profileVersion: number;
  target: string;
  name?: string;
  canvas?: { width: number; height: number; shape: "round" | "rect" };
  palettes?: {
    default: string;
    presets: Record<string, Record<string, string>>;
  };
  fonts?: Record<
    string,
    { source: "catalog" | "asset"; family?: string; weight?: number; asset?: string; license?: string }
  >;
  background?: {
    type: "solid" | "linearGradient" | "pattern" | "image" | "theme";
    baseColor?: string;
    colors?: string[];
    angle?: number;
    pattern?: "scanlines" | "grid" | "dots";
    patternColor?: string;
    lineSpacing?: number;
    lineThickness?: number;
    asset?: string;
    theme?: string;
  };
  theme?: string;
  aod: {
    enabled: boolean;
    maxOnPixelRatio?: number;
    dimColor?: string;
    pixelShift?: boolean;
  };
  nodes: CffV3Node[];
  platformOverrides?: Record<string, unknown>;
}

export interface SimulationState {
  clock: string;
  date: string;
  battery_pct: number;
  steps: number;
  heart_rate: number;
  weather_temp: number;
  weather_condition: "clear_night" | "clear_day" | "cloudy";
  sunrise: string;
  notification_count: number;
  alarm_count: number;
  bluetooth_connected: number;
  aod: boolean;
  mipColors: 64 | 16 | null;
  palette: string;
}

export const DEFAULT_SIMULATION: SimulationState = {
  clock: "16:56:37",
  date: "2026-01-07",
  battery_pct: 50,
  steps: 6420,
  heart_rate: 72,
  weather_temp: 17,
  weather_condition: "clear_night",
  sunrise: "07:23",
  notification_count: 0,
  alarm_count: 0,
  bluetooth_connected: 1,
  aod: false,
  mipColors: null,
  palette: "",
};

const FONT_CSS_MAP: Record<string, string> = {
  "Share Tech Mono": "'Share Tech Mono', 'SF Mono', 'JetBrains Mono', ui-monospace, monospace",
  "Monofonto Condensed": "'Oswald', 'DIN Condensed', 'Arial Narrow', 'Roboto Condensed', sans-serif",
  "Chakra Petch": "'Chakra Petch', 'Arial Narrow', system-ui, sans-serif",
  "JetBrains Mono": "'JetBrains Mono', 'SF Mono', ui-monospace, monospace",
  Orbitron: "'Orbitron', system-ui, sans-serif",
  Inter: "'Inter', system-ui, -apple-system, sans-serif",
};

export function resolveFontCss(cff: CffV3Design, alias?: string): { family: string; weight: number } {
  const cfg = alias ? cff.fonts?.[alias] : undefined;
  const fam = cfg?.family || alias || "Inter";
  const weight = cfg?.weight ?? 600;
  return {
    family: FONT_CSS_MAP[fam] || `'${fam}', system-ui, sans-serif`,
    weight,
  };
}

export function resolvePalette(cff: CffV3Design, presetName?: string): Record<string, string> {
  const presets = cff.palettes?.presets;
  if (!presets) return {};
  const key = presetName && presets[presetName] ? presetName : cff.palettes?.default;
  if (key && presets[key]) return presets[key];
  const first = Object.keys(presets)[0];
  return first ? presets[first] : {};
}

export function resolveColorRef(
  ref: string | undefined,
  palette: Record<string, string>,
  fallback = "#FFFFFF",
): string {
  if (!ref) return fallback;
  if (ref.startsWith("$")) {
    return palette[ref.slice(1)] || fallback;
  }
  return ref;
}

// --- Safe CFF v3 Expression Evaluator (matches backend/apps/studio/cff_v3.py) ---

type V3Tok =
  | { k: "num"; v: number }
  | { k: "op"; v: string }
  | { k: "id"; v: string };

const LEX_RE = /\s*(?:(\d+(?:\.\d+)?|\.\d+)|(==|!=|>=|<=|&&|\|\||[+\-*/%><?:!(),])|([a-zA-Z_][a-zA-Z0-9_]*))/y;

function tokenizeV3(src: string): V3Tok[] {
  const toks: V3Tok[] = [];
  const trimmed = src.trim();
  let pos = 0;
  while (pos < trimmed.length) {
    LEX_RE.lastIndex = pos;
    const m = LEX_RE.exec(trimmed);
    if (!m || LEX_RE.lastIndex === pos) {
      throw new Error(`Unexpected token near ${trimmed.slice(pos, pos + 8)}`);
    }
    pos = LEX_RE.lastIndex;
    if (m[1] !== undefined) toks.push({ k: "num", v: Number(m[1]) });
    else if (m[2] !== undefined) toks.push({ k: "op", v: m[2] });
    else if (m[3] !== undefined) {
      const id = m[3];
      if (id === "and") toks.push({ k: "op", v: "&&" });
      else if (id === "or") toks.push({ k: "op", v: "||" });
      else if (id === "not") toks.push({ k: "op", v: "!" });
      else if (id === "true") toks.push({ k: "num", v: 1 });
      else if (id === "false") toks.push({ k: "num", v: 0 });
      else toks.push({ k: "id", v: id });
    }
  }
  return toks;
}

export function evalExprV3(expr: string, ctx: Record<string, number>): number {
  const toks = tokenizeV3(expr);
  let i = 0;
  const peek = () => toks[i];
  const take = () => toks[i++];

  function pTernary(): number {
    const c = pOr();
    if (peek()?.k === "op" && peek()?.v === "?") {
      take();
      const t = pTernary();
      if (peek()?.k === "op" && peek()?.v === ":") take();
      const f = pTernary();
      return c !== 0 ? t : f;
    }
    return c;
  }
  function pOr(): number {
    let l = pAnd();
    while (peek()?.k === "op" && peek()?.v === "||") {
      take();
      const r = pAnd();
      l = l !== 0 || r !== 0 ? 1 : 0;
    }
    return l;
  }
  function pAnd(): number {
    let l = pCmp();
    while (peek()?.k === "op" && peek()?.v === "&&") {
      take();
      const r = pCmp();
      l = l !== 0 && r !== 0 ? 1 : 0;
    }
    return l;
  }
  function pCmp(): number {
    let l = pAdd();
    while (peek()?.k === "op" && ["==", "!=", ">", "<", ">=", "<="].includes(String(peek()?.v))) {
      const op = String(take().v);
      const r = pAdd();
      if (op === "==") l = Math.abs(l - r) < 1e-9 ? 1 : 0;
      else if (op === "!=") l = Math.abs(l - r) >= 1e-9 ? 1 : 0;
      else if (op === ">") l = l > r ? 1 : 0;
      else if (op === "<") l = l < r ? 1 : 0;
      else if (op === ">=") l = l >= r ? 1 : 0;
      else l = l <= r ? 1 : 0;
    }
    return l;
  }
  function pAdd(): number {
    let l = pMul();
    while (peek()?.k === "op" && (peek()?.v === "+" || peek()?.v === "-")) {
      const op = String(take().v);
      const r = pMul();
      l = op === "+" ? l + r : l - r;
    }
    return l;
  }
  function pMul(): number {
    let l = pUnary();
    while (peek()?.k === "op" && ["*", "/", "%"].includes(String(peek()?.v))) {
      const op = String(take().v);
      const r = pUnary();
      if (op === "*") l *= r;
      else if (op === "/") l = r === 0 ? 0 : l / r;
      else l = r === 0 ? 0 : l % r;
    }
    return l;
  }
  function pUnary(): number {
    if (peek()?.k === "op" && ["+", "-", "!"].includes(String(peek()?.v))) {
      const op = String(take().v);
      const v = pUnary();
      if (op === "-") return -v;
      if (op === "!") return v === 0 ? 1 : 0;
      return v;
    }
    return pPrimary();
  }
  function pPrimary(): number {
    const t = peek();
    if (!t) return 0;
    if (t.k === "num") {
      take();
      return t.v;
    }
    if (t.k === "id") {
      take();
      if (peek()?.k === "op" && peek()?.v === "(") {
        take();
        const args: number[] = [];
        if (!(peek()?.k === "op" && peek()?.v === ")")) {
          args.push(pTernary());
          while (peek()?.k === "op" && peek()?.v === ",") {
            take();
            args.push(pTernary());
          }
        }
        if (peek()?.k === "op" && peek()?.v === ")") take();
        if (t.v === "min") return Math.min(args[0] ?? 0, args[1] ?? 0);
        if (t.v === "max") return Math.max(args[0] ?? 0, args[1] ?? 0);
        if (t.v === "clamp") return Math.max(args[1] ?? 0, Math.min(args[2] ?? 1, args[0] ?? 0));
        if (t.v === "round") return Math.round(args[0] ?? 0);
        if (t.v === "abs") return Math.abs(args[0] ?? 0);
        return 0;
      }
      return Number(ctx[t.v] ?? 0);
    }
    if (t.k === "op" && t.v === "(") {
      take();
      const inner = pTernary();
      if (peek()?.k === "op" && peek()?.v === ")") take();
      return inner;
    }
    return 0;
  }
  const out = pTernary();
  return Number.isFinite(out) ? out : 0;
}

export function evalCondV3(expr: string | undefined, ctx: Record<string, number>): boolean {
  if (!expr) return true;
  try {
    return evalExprV3(expr, ctx) !== 0;
  } catch {
    return true;
  }
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];

export function formatTimeV3(clock: string, fmt: string, aod = false): string {
  const parts = (clock || "16:56:37").split(":");
  const hh = Number(parts[0] ?? 16) % 24;
  const mm = Number(parts[1] ?? 56) % 60;
  const ss = Number(parts[2] ?? 37) % 60;
  const p = (n: number) => String(Math.floor(n)).padStart(2, "0");
  if (aod && (fmt === "ss" || fmt === ":ss")) return "";
  if (aod && fmt === "HH:mm:ss") fmt = "HH:mm";
  if (fmt === "HH:mm:ss") return `${p(hh)}:${p(mm)}:${p(ss)}`;
  if (fmt === "hh:mm") return `${p(hh % 12 || 12)}:${p(mm)}`;
  if (fmt === "HH") return p(hh);
  if (fmt === "mm") return p(mm);
  if (fmt === "ss") return p(ss);
  if (fmt === ":ss") return `:${p(ss)}`;
  if (fmt === "a") return hh >= 12 ? "PM" : "AM";
  return `${p(hh)}:${p(mm)}`;
}

export function formatDateV3(dateStr: string, fmt: string, uppercase = false): string {
  const m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec((dateStr || "").trim());
  const y = m ? Number(m[1]) : 2026;
  const mo = m ? Math.max(1, Math.min(12, Number(m[2]))) : 1;
  const d = m ? Math.max(1, Math.min(31, Number(m[3]))) : 7;
  const dt = new Date(Date.UTC(y, mo - 1, d));
  const wd = WEEKDAYS[dt.getUTCDay()];
  const mon = MONTHS[mo - 1];
  const dd = String(d).padStart(2, "0");
  const mm = String(mo).padStart(2, "0");
  let out = dd;
  if (fmt === "MMM d") out = `${mon} ${d}`;
  else if (fmt === "MMM dd") out = `${mon} ${dd}`;
  else if (fmt === "EEE, MMM d") out = `${wd}, ${mon} ${d}`;
  else if (fmt === "EEE dd") out = `${wd} ${dd}`;
  else if (fmt === "EEE") out = wd;
  else if (fmt === "MM-dd") out = `${mm}-${dd}`;
  else if (fmt === "yyyy-MM-dd") out = `${String(y).padStart(4, "0")}-${mm}-${dd}`;
  return uppercase ? out.toUpperCase() : out;
}
