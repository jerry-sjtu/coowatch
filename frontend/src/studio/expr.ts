import type { AodConfig, Design, Layer, LayerType } from "./types";

export const EXPR_VARIABLES = new Set([
  "battery_pct",
  "steps",
  "heart_rate",
  "calories",
  "weather_temp",
  "body_battery",
  "hour",
  "minute",
  "second",
  "day",
]);

export const EXPR_FUNCTIONS: Record<string, number> = {
  min: 2,
  max: 2,
  clamp: 3,
  round: 1,
  abs: 1,
};

export const EXPR_MAX_DEPTH = 6;
export const EXPR_MAX_NODES = 32;
const EXPR_RE = /^[a-zA-Z0-9_+\-*/%().,\s]+$/;

export const SAMPLE_METRICS: Record<
  string,
  { raw: string; val: number; goal: number; tpl: string }
> = {
  battery_pct: { raw: "85", val: 85, goal: 100, tpl: "{value}%" },
  steps: { raw: "6420", val: 6420, goal: 10000, tpl: "{value}" },
  heart_rate: { raw: "72", val: 72, goal: 200, tpl: "{value} BPM" },
  calories: { raw: "320", val: 320, goal: 600, tpl: "{value} kcal" },
  weather_temp: { raw: "22", val: 22, goal: 40, tpl: "{value}°C" },
  body_battery: { raw: "78", val: 78, goal: 100, tpl: "{value}" },
};

export const SAMPLE_EXPR_CONTEXT: Record<string, number> = {
  battery_pct: 85,
  steps: 6420,
  heart_rate: 72,
  calories: 320,
  weather_temp: 22,
  body_battery: 78,
  hour: 8,
  minute: 8,
  second: 0,
  day: 28,
};

export class ExpressionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ExpressionError";
  }
}

export type ExprNode =
  | { kind: "lit"; value: number }
  | { kind: "var"; name: string }
  | { kind: "unary"; op: "+" | "-"; operand: ExprNode }
  | { kind: "bin"; op: "+" | "-" | "*" | "/" | "%"; left: ExprNode; right: ExprNode }
  | { kind: "call"; name: string; args: ExprNode[] };

type Token =
  | { kind: "num"; value: number }
  | { kind: "ident"; value: string }
  | { kind: "op"; value: "+" | "-" | "*" | "/" | "%" }
  | { kind: "lparen" }
  | { kind: "rparen" }
  | { kind: "comma" };

function tokenize(src: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    if (ch === "(") {
      tokens.push({ kind: "lparen" });
      i++;
      continue;
    }
    if (ch === ")") {
      tokens.push({ kind: "rparen" });
      i++;
      continue;
    }
    if (ch === ",") {
      tokens.push({ kind: "comma" });
      i++;
      continue;
    }
    if (ch === "+" || ch === "-" || ch === "*" || ch === "/" || ch === "%") {
      tokens.push({ kind: "op", value: ch });
      i++;
      continue;
    }
    if ((ch >= "0" && ch <= "9") || ch === ".") {
      const start = i;
      let dots = 0;
      while (i < src.length && ((src[i] >= "0" && src[i] <= "9") || src[i] === ".")) {
        if (src[i] === ".") dots++;
        i++;
      }
      if (i < src.length && /[a-zA-Z_]/.test(src[i])) {
        throw new ExpressionError("Invalid numeric literal in expression");
      }
      const raw = src.slice(start, i);
      if (dots > 1 || raw === ".") {
        throw new ExpressionError("Invalid numeric literal in expression");
      }
      if (!raw.includes(".") && /^0+[1-9]/.test(raw)) {
        throw new ExpressionError(
          "Leading zeros in decimal integer literals are not permitted",
        );
      }
      const num = Number(raw);
      if (!Number.isFinite(num)) {
        throw new ExpressionError("Expression constants must be finite numbers");
      }
      tokens.push({ kind: "num", value: num });
      continue;
    }
    if (/[a-zA-Z_]/.test(ch)) {
      const start = i;
      while (i < src.length && /[a-zA-Z0-9_]/.test(src[i])) {
        i++;
      }
      tokens.push({ kind: "ident", value: src.slice(start, i) });
      continue;
    }
    throw new ExpressionError(`Unexpected character '${ch}' in expression`);
  }
  return tokens;
}

function pythonRound(x: number): number {
  if (!Number.isFinite(x)) return 0;
  const floor = Math.floor(x);
  const frac = x - floor;
  if (Math.abs(frac - 0.5) < 1e-12) {
    const res = floor % 2 === 0 ? floor : floor + 1;
    return res === 0 ? 0 : res;
  }
  const res = Math.round(x);
  return res === 0 ? 0 : res;
}

function pythonMod(a: number, b: number): number {
  if (b === 0) return 0;
  const res = a - Math.floor(a / b) * b;
  return res === 0 ? 0 : res;
}

function tryConstValue(node: ExprNode): number | null {
  if (node.kind === "lit") return node.value;
  if (node.kind === "var") return null;
  if (node.kind === "unary") {
    const inner = tryConstValue(node.operand);
    if (inner === null) return null;
    return node.op === "+" ? inner : -inner;
  }
  if (node.kind === "bin") {
    const left = tryConstValue(node.left);
    const right = tryConstValue(node.right);
    if (left === null || right === null) return null;
    if (node.op === "+") return left + right;
    if (node.op === "-") return left - right;
    if (node.op === "*") return left * right;
    if (node.op === "/") {
      if (right === 0) throw new ExpressionError("Division by zero in expression");
      return left / right;
    }
    if (right === 0) throw new ExpressionError("Modulo by zero in expression");
    return pythonMod(left, right);
  }
  const args = node.args.map(tryConstValue);
  if (args.some((a) => a === null)) return null;
  const nums = args as number[];
  if (node.name === "min") return Math.min(nums[0], nums[1]);
  if (node.name === "max") return Math.max(nums[0], nums[1]);
  if (node.name === "clamp") return Math.max(nums[1], Math.min(nums[2], nums[0]));
  if (node.name === "round") return pythonRound(nums[0]);
  if (node.name === "abs") return Math.abs(nums[0]);
  return null;
}

function validateAst(node: ExprNode): void {
  let nodeCount = 0;
  function walk(cur: ExprNode, depth: number): void {
    if (depth > EXPR_MAX_DEPTH) {
      throw new ExpressionError("Expression exceeds maximum nesting depth");
    }
    nodeCount += 1;
    if (nodeCount > EXPR_MAX_NODES) {
      throw new ExpressionError("Expression exceeds maximum node count");
    }
    if (cur.kind === "lit") {
      if (!Number.isFinite(cur.value)) {
        throw new ExpressionError("Expression constants must be finite numbers");
      }
      return;
    }
    if (cur.kind === "var") {
      if (!EXPR_VARIABLES.has(cur.name)) {
        throw new ExpressionError(`Disallowed expression variable: ${cur.name}`);
      }
      return;
    }
    if (cur.kind === "unary") {
      walk(cur.operand, depth + 1);
      return;
    }
    if (cur.kind === "bin") {
      walk(cur.left, depth + 1);
      walk(cur.right, depth + 1);
      if (cur.op === "/" || cur.op === "%") {
        const constRight = tryConstValue(cur.right);
        if (constRight !== null && constRight === 0) {
          throw new ExpressionError(
            "Literal division or modulo by zero is not allowed",
          );
        }
      }
      return;
    }
    if (!(cur.name in EXPR_FUNCTIONS)) {
      throw new ExpressionError(`Disallowed function call in expression: ${cur.name}`);
    }
    const expected = EXPR_FUNCTIONS[cur.name];
    if (cur.args.length !== expected) {
      throw new ExpressionError(
        `Function '${cur.name}' requires ${expected} argument(s)`,
      );
    }
    for (const arg of cur.args) {
      walk(arg, depth + 1);
    }
  }
  walk(node, 1);
}

export function parseExpression(expr: string): ExprNode {
  if (typeof expr !== "string") {
    throw new ExpressionError("Expression must be a string");
  }
  const stripped = expr.trim();
  if (expr.length < 1 || expr.length > 64 || !stripped || !EXPR_RE.test(expr)) {
    throw new ExpressionError("Invalid expression characters or length");
  }
  const tokens = tokenize(stripped);
  let pos = 0;

  const peek = () => tokens[pos];
  const consume = () => tokens[pos++];

  function parseExpr(): ExprNode {
    let left = parseTerm();
    while (true) {
      const tok = peek();
      if (tok && tok.kind === "op" && (tok.value === "+" || tok.value === "-")) {
        consume();
        const right = parseTerm();
        left = { kind: "bin", op: tok.value, left, right };
      } else {
        break;
      }
    }
    return left;
  }

  function parseTerm(): ExprNode {
    let left = parseUnary();
    while (true) {
      const tok = peek();
      if (
        tok &&
        tok.kind === "op" &&
        (tok.value === "*" || tok.value === "/" || tok.value === "%")
      ) {
        consume();
        const right = parseUnary();
        left = { kind: "bin", op: tok.value, left, right };
      } else {
        break;
      }
    }
    return left;
  }

  function parseUnary(): ExprNode {
    const tok = peek();
    if (tok && tok.kind === "op" && (tok.value === "+" || tok.value === "-")) {
      consume();
      return { kind: "unary", op: tok.value, operand: parseUnary() };
    }
    return parsePrimary();
  }

  function parsePrimary(): ExprNode {
    const tok = peek();
    if (!tok) {
      throw new ExpressionError("Invalid expression syntax");
    }
    if (tok.kind === "num") {
      consume();
      return { kind: "lit", value: tok.value };
    }
    if (tok.kind === "ident") {
      consume();
      const next = peek();
      if (next && next.kind === "lparen") {
        consume();
        const args: ExprNode[] = [];
        if (peek()?.kind !== "rparen") {
          args.push(parseExpr());
          while (peek()?.kind === "comma") {
            consume();
            args.push(parseExpr());
          }
        }
        const close = consume();
        if (!close || close.kind !== "rparen") {
          throw new ExpressionError("Unclosed function call parenthesis");
        }
        return { kind: "call", name: tok.value, args };
      }
      return { kind: "var", name: tok.value };
    }
    if (tok.kind === "lparen") {
      consume();
      const inner = parseExpr();
      const close = consume();
      if (!close || close.kind !== "rparen") {
        throw new ExpressionError("Unmatched parenthesis in expression");
      }
      return inner;
    }
    throw new ExpressionError("Invalid expression syntax");
  }

  const ast = parseExpr();
  if (pos < tokens.length) {
    throw new ExpressionError("Unexpected trailing tokens in expression");
  }
  validateAst(ast);
  return ast;
}

export function validateExpression(expr: string): {
  valid: boolean;
  error?: string;
} {
  try {
    parseExpression(expr);
    return { valid: true };
  } catch (e) {
    return { valid: false, error: (e as Error).message };
  }
}

function evalNode(node: ExprNode, context: Record<string, number>): number {
  if (node.kind === "lit") return node.value;
  if (node.kind === "var") return Number(context[node.name] ?? 0);
  if (node.kind === "unary") {
    const val = evalNode(node.operand, context);
    return node.op === "+" ? val : -val;
  }
  if (node.kind === "bin") {
    const left = evalNode(node.left, context);
    const right = evalNode(node.right, context);
    if (node.op === "+") return left + right;
    if (node.op === "-") return left - right;
    if (node.op === "*") return left * right;
    if (node.op === "/") return right === 0 ? 0 : left / right;
    return pythonMod(left, right);
  }
  const args = node.args.map((a) => evalNode(a, context));
  if (node.name === "min") return Math.min(args[0], args[1]);
  if (node.name === "max") return Math.max(args[0], args[1]);
  if (node.name === "clamp") return Math.max(args[1], Math.min(args[2], args[0]));
  if (node.name === "round") return pythonRound(args[0]);
  return Math.abs(args[0]);
}

export function evalExpression(
  expr: string,
  context: Record<string, number> = SAMPLE_EXPR_CONTEXT,
): number {
  const ast = parseExpression(expr);
  const res = evalNode(ast, context);
  return Number.isFinite(res) ? res : 0;
}

export function formatExprNumber(val: number): string {
  if (!Number.isFinite(val)) return "0";
  const rounded = Math.round(val);
  if (Math.abs(val - rounded) < 1e-9) return String(rounded);
  return String(Number(val.toFixed(2)));
}

// --- Cross-platform Design Projection (matching backend/apps/studio/design.py) ---

export type TargetPlatform = "wearos" | "garmin" | "huawei" | "apple";

const PLATFORM_GEOMETRY: Record<
  TargetPlatform,
  { target: string; width: number; height: number; radius: number }
> = {
  huawei: { target: "huawei-round-pilot", width: 466, height: 466, radius: 0.5 },
  apple: { target: "apple-photos-pilot", width: 396, height: 484, radius: 0.21 },
  wearos: { target: "wearos-round-450", width: 450, height: 450, radius: 0.5 },
  garmin: { target: "garmin-round-454", width: 454, height: 454, radius: 0.5 },
};

const APPLE_CLOCK_LAYER: Layer = {
  id: "clock",
  type: "time",
  anchor: [0.5, 0.23],
  format: "HH:mm",
  size: 0.16,
  color: "#FFFFFF",
  locked: true,
};

const GARMIN_SAFE_LIMIT = 0.4849;
const WEAROS_SAFE_LIMIT = 0.4899;

const V2_FIELD_BOUNDS: Record<
  string,
  Partial<Record<keyof Layer, [number, number]>>
> = {
  image: { size: [0.03, 2.0] },
  animation: { size: [0.03, 1.5] },
  complication: { size: [0.05, 0.45] },
  time: { size: [0.03, 0.4] },
  date: { size: [0.03, 0.4] },
  metric: { size: [0.03, 0.4] },
  hand: { length: [0.05, 0.5], width: [0.005, 0.1], pivotRadius: [0.0, 0.08] },
  arc: { radius: [0.05, 0.5], stroke: [0.005, 0.1] },
};

function clampNum(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

function round6(v: number): number {
  return Math.round(v * 1e6) / 1e6;
}

function deepClone<T>(v: T): T {
  return JSON.parse(JSON.stringify(v));
}

export function detectPlatformFromTarget(target: string): TargetPlatform {
  if (target.startsWith("wearos")) return "wearos";
  if (target.startsWith("garmin")) return "garmin";
  if (target.startsWith("apple")) return "apple";
  return "huawei";
}

function textHalfExtents(layer: Layer): [number, number] {
  const ltype = layer.type;
  if (ltype === "time") {
    const s = layer.size ?? 0.17;
    const wMult = layer.format === "HH:mm:ss" ? 4.5 : 3.04;
    return [(s * wMult) / 2, (s * 1.12) / 2];
  }
  if (ltype === "date") {
    const s = layer.size ?? 0.07;
    const fmt = layer.format || "dd";
    const wMult = fmt === "dd" ? 1.37 : fmt === "MM-dd" ? 2.9 : 3.5;
    return [(s * wMult) / 2, (s * 1.12) / 2];
  }
  if (ltype === "complication") {
    const s = layer.size ?? 0.18;
    return [s / 2, s / 2];
  }
  if (ltype === "animation") {
    const s = layer.size ?? 0.3;
    return [s / 2, s / 2];
  }
  const s = layer.size ?? 0.07;
  const entry =
    SAMPLE_METRICS[layer.binding || "battery_pct"] ?? SAMPLE_METRICS.battery_pct;
  let raw = entry.raw;
  if (layer.expression) {
    try {
      raw = formatExprNumber(evalExpression(layer.expression, SAMPLE_EXPR_CONTEXT));
    } catch {
      // Keep sample metric string if expression is currently incomplete while typing
    }
  }
  const tpl = layer.template || entry.tpl;
  const text = tpl.includes("{value}") ? tpl.replace(/\{value\}/g, raw) : tpl;
  const wMult = Math.max(1.37, text.length * 0.62);
  return [(s * wMult) / 2, (s * 1.12) / 2];
}

function clampBoxToRound(
  gx: number,
  gy: number,
  halfW: number,
  halfH: number,
  layer: Layer,
  sizeBounds: [number, number] | undefined,
  defaultSize: number,
  safeLimit: number,
  limitThresh: number,
): [number, number, boolean] {
  const dx = gx - 0.5;
  const dy = gy - 0.5;
  if (Math.hypot(Math.abs(dx) + halfW, Math.abs(dy) + halfH) <= limitThresh) {
    return [gx, gy, false];
  }
  if (Math.hypot(halfW, halfH) > safeLimit) {
    const factor = safeLimit / Math.hypot(halfW, halfH);
    const baseSize = layer.size ?? defaultSize;
    if (sizeBounds) {
      layer.size = round6(clampNum(baseSize * factor, sizeBounds[0], sizeBounds[1]));
    }
    return [0.5, 0.5, true];
  }
  let lo = 0;
  let hi = 1;
  for (let i = 0; i < 40; i++) {
    const mid = (lo + hi) / 2;
    if (Math.hypot(Math.abs(mid * dx) + halfW, Math.abs(mid * dy) + halfH) <= safeLimit) {
      lo = mid;
    } else {
      hi = mid;
    }
  }
  return [0.5 + lo * dx, 0.5 + lo * dy, true];
}

export function projectDesignToPlatform(
  sourceDesign: Design,
  targetPlatform: TargetPlatform,
): { design: Design; warnings: string[] } {
  const srcCff = deepClone(sourceDesign);
  const sourcePlatform = detectPlatformFromTarget(srcCff.target || "");
  const geom = PLATFORM_GEOMETRY[sourcePlatform];
  const maxDim = Math.max(geom.width, geom.height);
  const scaleX = geom.width / maxDim;
  const scaleY = geom.height / maxDim;
  const scaleDim = Math.min(geom.width, geom.height) / maxDim;
  const isV1 = (srcCff.schemaVersion ?? 1) === 1;
  const warnings: string[] = [];

  if (targetPlatform === "wearos" || targetPlatform === "garmin") {
    const limitThresh = targetPlatform === "garmin" ? 0.485 : 0.49;
    const safeLimit =
      targetPlatform === "garmin" ? GARMIN_SAFE_LIMIT : WEAROS_SAFE_LIMIT;
    const targetLabel = targetPlatform === "garmin" ? "Garmin" : "Wear OS";
    const targetDimLabel =
      targetPlatform === "garmin" ? "454x454" : "450x450";

    let aod: AodConfig;
    if (isV1 || !srcCff.aod) {
      aod = {
        enabled: true,
        maxOnPixelRatio: 0.1,
        dimColor: "#8A8A8A",
        pixelShift: true,
      };
    } else {
      aod = deepClone(srcCff.aod);
      aod.enabled = Boolean(aod.enabled ?? true);
      if (targetPlatform === "garmin" && (aod.maxOnPixelRatio ?? 0.1) > 0.1) {
        aod.maxOnPixelRatio = 0.1;
        warnings.push(
          "Clamped aod.maxOnPixelRatio to 0.10 for Garmin AMOLED burn-in compliance.",
        );
      } else if (aod.maxOnPixelRatio === undefined) {
        aod.maxOnPixelRatio = 0.1;
      }
      aod.dimColor ??= "#8A8A8A";
      aod.pixelShift ??= true;
    }

    const layers: Layer[] = [];
    for (const rawLayer of srcCff.layers || []) {
      const layer = deepClone(rawLayer);
      const ltype: LayerType = layer.type;
      const bounds = V2_FIELD_BOUNDS[ltype] || {};

      const ax = layer.anchor?.[0] ?? 0.5;
      const ay = layer.anchor?.[1] ?? 0.5;
      let gx = clampNum(0.5 + (ax - 0.5) * scaleX, 0, 1);
      let gy = clampNum(0.5 + (ay - 0.5) * scaleY, 0, 1);

      for (const [field, range] of Object.entries(bounds) as [
        keyof Layer,
        [number, number],
      ][]) {
        const currentVal = layer[field];
        if (typeof currentVal === "number") {
          (layer as unknown as Record<string, unknown>)[field] = round6(
            clampNum(currentVal * scaleDim, range[0], range[1]),
          );
        }
      }

      let clamped = false;
      const dx = gx - 0.5;
      const dy = gy - 0.5;
      const dist = Math.hypot(dx, dy);

      if (ltype === "image" || (ltype === "animation" && (layer.size ?? 0.3) >= 0.95)) {
        if (dist > limitThresh) {
          const t = safeLimit / dist;
          gx = 0.5 + dx * t;
          gy = 0.5 + dy * t;
          clamped = true;
        }
      } else if (ltype === "hand" || ltype === "arc") {
        let reach =
          ltype === "hand"
            ? (layer.length ?? 0.3)
            : (layer.radius ?? 0.45) + (layer.stroke ?? 0.025) / 2;
        if (dist + reach > limitThresh) {
          clamped = true;
          if (reach > safeLimit) {
            if (ltype === "hand") {
              const r = bounds.length!;
              layer.length = round6(clampNum(safeLimit, r[0], r[1]));
              reach = layer.length;
            } else {
              const rRad = bounds.radius!;
              const rStroke = bounds.stroke!;
              const strokeVal = layer.stroke ?? 0.025;
              layer.radius = round6(clampNum(safeLimit - strokeVal / 2, rRad[0], rRad[1]));
              if (layer.radius + strokeVal / 2 > safeLimit) {
                layer.stroke = round6(
                  clampNum((safeLimit - layer.radius) * 2, rStroke[0], rStroke[1]),
                );
              }
              reach = layer.radius + (layer.stroke ?? strokeVal) / 2;
            }
          }
          if (dist > 0 && dist + reach > safeLimit) {
            const maxDist = Math.max(0, safeLimit - reach);
            const t = maxDist / dist;
            gx = 0.5 + dx * t;
            gy = 0.5 + dy * t;
          }
        }
      } else if (ltype === "complication" || ltype === "animation") {
        const [hw, hh] = textHalfExtents(layer);
        const defSz = ltype === "complication" ? 0.18 : 0.3;
        [gx, gy, clamped] = clampBoxToRound(
          gx,
          gy,
          hw,
          hh,
          layer,
          bounds.size,
          defSz,
          safeLimit,
          limitThresh,
        );
      } else {
        const [hw, hh] = textHalfExtents(layer);
        const defSz = ltype === "time" ? 0.17 : 0.07;
        [gx, gy, clamped] = clampBoxToRound(
          gx,
          gy,
          hw,
          hh,
          layer,
          bounds.size,
          defSz,
          safeLimit,
          limitThresh,
        );
      }

      layer.anchor = [round6(clampNum(gx, 0, 1)), round6(clampNum(gy, 0, 1))];
      if (clamped) {
        warnings.push(
          `Layer '${layer.id}' was clamped to fit the ${targetLabel} round safe area (${targetDimLabel}).`,
        );
      }

      if (isV1) {
        if (ltype === "image") {
          layer.aodVisible ??= false;
          layer.aodStyle ??= "hide";
        } else if (ltype === "time") {
          layer.aodVisible ??= true;
          layer.aodStyle ??= "outline";
        } else if (ltype === "date") {
          layer.aodVisible ??= true;
          layer.aodStyle ??= "keep";
        }
      }

      if (sourcePlatform === "apple" && layer.locked) {
        layer.locked = false;
        warnings.push(
          `Unlocked Apple system clock layer '${layer.id}' for ${targetLabel} customization.`,
        );
      }

      if (ltype === "metric" || ltype === "arc") {
        const binding = layer.binding;
        const expr = layer.expression || "";
        if (targetPlatform === "garmin") {
          if (binding === "body_battery") {
            if (!layer.fallback) layer.fallback = "battery_pct";
            warnings.push(
              `Metric '${layer.id}' (body_battery) uses SensorHistory.getBodyBatteryHistory() with fallback '${layer.fallback}'.`,
            );
          } else if (binding === "weather_temp") {
            warnings.push(
              `Metric '${layer.id}' (weather_temp) uses Toybox.Weather runtime guard and fallback when unavailable.`,
            );
          } else if (binding === "calories" && sourcePlatform === "wearos") {
            warnings.push(
              `Metric '${layer.id}' (calories) derived from Wear OS maps to Garmin ActivityMonitor.getInfo().calories.`,
            );
          }
        } else {
          if (binding === "body_battery" || expr.includes("body_battery")) {
            if (!layer.fallback) layer.fallback = "battery_pct";
            warnings.push(
              `Metric '${layer.id}' (body_battery) is Garmin-specific; Wear OS falls back to '${layer.fallback || "battery_pct"}'.`,
            );
          }
        }
      }

      if (
        targetPlatform === "garmin" &&
        ltype === "hand" &&
        layer.unit === "second" &&
        layer.aodVisible === true
      ) {
        layer.aodVisible = false;
        warnings.push(
          `Second hand layer '${layer.id}' cannot remain visible in Garmin AOD; forced aodVisible=False.`,
        );
      }

      if (
        targetPlatform === "wearos" &&
        ltype === "complication" &&
        (layer.defaultProvider === "HEART_RATE" || layer.defaultProvider === "WEATHER")
      ) {
        warnings.push(
          `Complication '${layer.id}' defaultProvider '${layer.defaultProvider}' is unavailable as a WFF system provider and falls back to 'EMPTY'.`,
        );
      }

      layers.push(layer);
    }

    return {
      design: {
        schemaVersion: 2,
        profileVersion: 1,
        target: PLATFORM_GEOMETRY[targetPlatform].target,
        theme: srcCff.theme || "tide",
        aod,
        layers,
      },
      warnings,
    };
  }

  if (targetPlatform === "huawei") {
    if (srcCff.aod) {
      warnings.push(
        "Huawei CFF v1 does not support AOD configuration; stripped 'aod' settings.",
      );
    }
    const layers: Layer[] = [];
    for (const rawLayer of srcCff.layers || []) {
      const ltype = rawLayer.type;
      if (
        ltype === "hand" ||
        ltype === "metric" ||
        ltype === "arc" ||
        ltype === "complication" ||
        ltype === "animation"
      ) {
        warnings.push(
          `Dropped unsupported '${ltype}' layer '${rawLayer.id}' when mapping to Huawei CFF v1.`,
        );
        continue;
      }
      const layer: Layer = {
        id: rawLayer.id,
        type: ltype,
        anchor: [
          round6(clampNum(0.5 + (rawLayer.anchor[0] - 0.5) * scaleX, 0, 1)),
          round6(clampNum(0.5 + (rawLayer.anchor[1] - 0.5) * scaleY, 0, 1)),
        ],
      };
      if (rawLayer.locked !== undefined) {
        if (sourcePlatform === "apple" && rawLayer.locked) {
          layer.locked = false;
          warnings.push(
            `Unlocked Apple system clock layer '${rawLayer.id}' for Huawei customization.`,
          );
        } else {
          layer.locked = Boolean(rawLayer.locked);
        }
      }
      if (
        rawLayer.aodVisible !== undefined ||
        rawLayer.aodStyle !== undefined ||
        rawLayer.aodColor !== undefined
      ) {
        warnings.push(
          `Stripped v2 AOD properties from layer '${rawLayer.id}' for Huawei CFF v1.`,
        );
      }
      if (ltype === "image") {
        layer.asset = rawLayer.asset;
        layer.crop = deepClone(rawLayer.crop || [0, 0, 1, 1]);
        if (rawLayer.fit !== "cover") {
          warnings.push(
            `Image layer '${rawLayer.id}' fit '${rawLayer.fit}' converted to 'cover' for Huawei CFF v1.`,
          );
        }
        layer.fit = "cover";
        if (rawLayer.size !== undefined) {
          layer.size = round6(clampNum(rawLayer.size * scaleDim, 0.03, 2));
        }
        const dx = layer.anchor[0] - 0.5;
        const dy = layer.anchor[1] - 0.5;
        const dist = Math.hypot(dx, dy);
        if (dist > 0.485) {
          const t = GARMIN_SAFE_LIMIT / dist;
          layer.anchor = [
            round6(clampNum(0.5 + dx * t, 0, 1)),
            round6(clampNum(0.5 + dy * t, 0, 1)),
          ];
          warnings.push(
            `Layer '${layer.id}' was clamped to fit the Huawei round safe area (466x466).`,
          );
        }
      } else if (ltype === "time" || ltype === "date") {
        const expectedFmt = ltype === "time" ? "HH:mm" : "dd";
        if (rawLayer.format !== expectedFmt) {
          warnings.push(
            `${ltype === "time" ? "Time" : "Date"} layer '${rawLayer.id}' format '${rawLayer.format}' converted to '${expectedFmt}' for Huawei CFF v1.`,
          );
        }
        layer.format = expectedFmt;
        layer.color = rawLayer.color || "#FFFFFF";
        if (rawLayer.font) layer.font = rawLayer.font;
        const defSz = ltype === "time" ? 0.17 : 0.07;
        layer.size = round6(clampNum((rawLayer.size ?? defSz) * scaleDim, 0.03, 0.4));
        const [hw, hh] = textHalfExtents(layer);
        const [gx, gy, clamped] = clampBoxToRound(
          layer.anchor[0],
          layer.anchor[1],
          hw,
          hh,
          layer,
          [0.03, 0.4],
          defSz,
          GARMIN_SAFE_LIMIT,
          0.485,
        );
        layer.anchor = [round6(clampNum(gx, 0, 1)), round6(clampNum(gy, 0, 1))];
        if (clamped) {
          warnings.push(
            `Layer '${layer.id}' was clamped to fit the Huawei round safe area (466x466).`,
          );
        }
      }
      layers.push(layer);
    }
    const capped = layers.length > 12 ? layers.slice(0, 12) : layers;
    if (layers.length > 12) {
      warnings.push("Truncated layers to 12 for Huawei CFF v1 limit.");
    }
    return {
      design: {
        schemaVersion: 1,
        profileVersion: 1,
        target: "huawei-round-pilot",
        theme: srcCff.theme || "tide",
        layers: capped,
      },
      warnings,
    };
  }

  // targetPlatform === "apple"
  if (srcCff.aod) {
    warnings.push(
      "Apple Photos CFF v1 does not support AOD configuration; stripped 'aod' settings.",
    );
  }
  const imageLayers: Layer[] = [];
  for (const rawLayer of srcCff.layers || []) {
    if (rawLayer.type !== "image") {
      if (
        sourcePlatform === "apple" &&
        rawLayer.id === APPLE_CLOCK_LAYER.id &&
        rawLayer.type === "time" &&
        rawLayer.locked
      ) {
        continue;
      }
      warnings.push(
        `Dropped '${rawLayer.type}' layer '${rawLayer.id}' because Apple Photos only supports image layers beneath the system clock.`,
      );
      continue;
    }
    const lid = rawLayer.id === APPLE_CLOCK_LAYER.id ? `${rawLayer.id}_img` : rawLayer.id;
    const layer: Layer = {
      id: lid,
      type: "image",
      anchor: [
        round6(clampNum(rawLayer.anchor[0], 0, 1)),
        round6(clampNum(rawLayer.anchor[1], 0, 1)),
      ],
      asset: rawLayer.asset,
      fit: "cover",
      crop: deepClone(rawLayer.crop || [0, 0, 1, 1]),
    };
    if (rawLayer.fit !== "cover") {
      warnings.push(
        `Image layer '${rawLayer.id}' fit '${rawLayer.fit}' converted to 'cover' for Apple Photos.`,
      );
    }
    if (rawLayer.size !== undefined) {
      layer.size = round6(clampNum(rawLayer.size, 0.03, 2));
    }
    if (rawLayer.locked !== undefined) {
      layer.locked = Boolean(rawLayer.locked);
    }
    imageLayers.push(layer);
  }
  const cappedImages =
    imageLayers.length > 11 ? imageLayers.slice(0, 11) : imageLayers;
  if (imageLayers.length > 11) {
    warnings.push(
      "Truncated image layers to 11 to reserve top slot for Apple system clock.",
    );
  }
  return {
    design: {
      schemaVersion: 1,
      profileVersion: 1,
      target: "apple-photos-pilot",
      theme: srcCff.theme || "tide",
      layers: [...cappedImages, deepClone(APPLE_CLOCK_LAYER)],
    },
    warnings,
  };
}

// --- Garmin MIP Reflective Screen Quantization & Dithering ---

type RGB = [number, number, number];

export const MIP_PALETTE_64: RGB[] = (() => {
  const levels = [0, 85, 170, 255];
  const palette: RGB[] = [];
  for (const r of levels) {
    for (const g of levels) {
      for (const b of levels) {
        palette.push([r, g, b]);
      }
    }
  }
  return palette;
})();

export const MIP_PALETTE_16: RGB[] = [
  [0, 0, 0],
  [255, 255, 255],
  [170, 170, 170],
  [85, 85, 85],
  [255, 0, 0],
  [170, 0, 0],
  [0, 255, 0],
  [0, 170, 0],
  [0, 0, 255],
  [0, 0, 170],
  [0, 255, 255],
  [0, 170, 170],
  [255, 0, 255],
  [170, 0, 170],
  [255, 255, 0],
  [255, 85, 0],
];

function nearestPaletteColor(
  r: number,
  g: number,
  b: number,
  palette: RGB[],
): RGB {
  let best = palette[0];
  let bestDist = Infinity;
  for (let i = 0; i < palette.length; i++) {
    const p = palette[i];
    const dr = r - p[0];
    const dg = g - p[1];
    const db = b - p[2];
    const d = dr * dr + dg * dg + db * db;
    if (d < bestDist) {
      bestDist = d;
      best = p;
      if (d === 0) break;
    }
  }
  return best;
}

export function quantizeImageDataForMip(
  data: Uint8ClampedArray,
  width: number,
  height: number,
  colors: 64 | 16 = 64,
  dither = true,
): Uint8ClampedArray {
  if (width <= 0 || height <= 0 || data.length < width * height * 4) {
    return data;
  }
  const palette = colors === 16 ? MIP_PALETTE_16 : MIP_PALETTE_64;
  const buf = new Float32Array(width * height * 3);
  for (let i = 0, j = 0; i < width * height; i++, j += 4) {
    buf[i * 3] = data[j];
    buf[i * 3 + 1] = data[j + 1];
    buf[i * 3 + 2] = data[j + 2];
  }

  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = y * width + x;
      const pIdx = idx * 4;
      if (data[pIdx + 3] < 128) {
        data[pIdx] = 0;
        data[pIdx + 1] = 0;
        data[pIdx + 2] = 0;
        data[pIdx + 3] = 0;
        continue;
      }
      data[pIdx + 3] = 255;

      const bIdx = idx * 3;
      const oldR = clampNum(buf[bIdx], 0, 255);
      const oldG = clampNum(buf[bIdx + 1], 0, 255);
      const oldB = clampNum(buf[bIdx + 2], 0, 255);
      const [newR, newG, newB] =
        colors === 64
          ? [
              Math.round(oldR / 85) * 85,
              Math.round(oldG / 85) * 85,
              Math.round(oldB / 85) * 85,
            ]
          : nearestPaletteColor(oldR, oldG, oldB, palette);

      data[pIdx] = newR;
      data[pIdx + 1] = newG;
      data[pIdx + 2] = newB;

      if (dither) {
        const errR = oldR - newR;
        const errG = oldG - newG;
        const errB = oldB - newB;
        const spread = (nx: number, ny: number, weight: number) => {
          if (nx < 0 || nx >= width || ny >= height) return;
          const nIdx = ny * width + nx;
          if (data[nIdx * 4 + 3] < 128) return;
          const nb = nIdx * 3;
          buf[nb] += errR * weight;
          buf[nb + 1] += errG * weight;
          buf[nb + 2] += errB * weight;
        };
        spread(x + 1, y, 7 / 16);
        spread(x - 1, y + 1, 3 / 16);
        spread(x, y + 1, 5 / 16);
        spread(x + 1, y + 1, 1 / 16);
      }
    }
  }
  return data;
}

export interface MipImageData {
  data: Uint8ClampedArray;
  width: number;
  height: number;
}

export interface CanvasMipContext<T extends MipImageData = MipImageData> {
  canvas?: { width: number; height: number };
  getImageData: (sx: number, sy: number, sw: number, sh: number) => T;
  putImageData: (imageData: T, dx: number, dy: number) => void;
}

export function quantizeCanvasForMip<T extends MipImageData>(
  ctx: CanvasMipContext<T>,
  colors: 64 | 16 = 64,
  dither = true,
  width?: number,
  height?: number,
): void {
  const w = width ?? ctx.canvas?.width ?? 0;
  const h = height ?? ctx.canvas?.height ?? 0;
  if (w <= 0 || h <= 0) return;
  const imageData = ctx.getImageData(0, 0, w, h);
  quantizeImageDataForMip(imageData.data, w, h, colors, dither);
  ctx.putImageData(imageData, 0, 0);
}
