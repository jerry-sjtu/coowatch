import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  evalExpression,
  formatExprNumber,
  formatPreviewDate,
  MIP_PALETTE_16,
  parseExpression,
  parsePreviewDate,
  projectDesignToPlatform,
  quantizeCanvasForMip,
  validateExpression,
} from "../src/studio/expr.ts";

describe("Expression parser and evaluator", () => {
  it("evaluates arithmetic, precedence, unary ops, and functions", () => {
    assert.equal(evalExpression("2 + 3 * 4"), 14);
    assert.equal(evalExpression("(2 + 3) * 4"), 20);
    assert.equal(evalExpression("-5 + +12"), 7);
    assert.equal(evalExpression("min(steps, 5000)"), 5000);
    assert.equal(evalExpression("max(heart_rate, 100)"), 100);
    assert.equal(evalExpression("clamp(battery_pct + 30, 0, 100)"), 100);
    assert.equal(evalExpression("round(steps / 1000)"), 6);
    assert.equal(evalExpression("round(0.5)"), 0);
    assert.equal(evalExpression("round(1.5)"), 2);
    assert.equal(evalExpression("round(2.5)"), 2);
    assert.equal(evalExpression("round(-0.5)"), 0);
    assert.equal(evalExpression("round(-1.5)"), -2);
    assert.equal(evalExpression("-5 % 3"), 1);
    assert.equal(evalExpression("5 % -3"), -1);
    assert.equal(evalExpression("abs(weather_temp - 30)"), 8);
    assert.equal(
      evalExpression("hour * 60 + minute + second + day", {
        hour: 9,
        minute: 15,
        second: 20,
        day: 5,
      }),
      580,
    );
  });

  it("formats evaluated numbers cleanly", () => {
    assert.equal(formatExprNumber(42.0000000001), "42");
    assert.equal(formatExprNumber(6.42), "6.42");
    assert.equal(formatExprNumber(Number.NaN), "0");
  });

  it("rejects unknown variables, disallowed functions, wrong arity, and bad syntax", () => {
    for (const bad of [
      "",
      "   ",
      "unknown_var + 1",
      "eval(1)",
      "sin(hour)",
      "min(1)",
      "clamp(1, 2)",
      "steps; alert(1)",
      "a".repeat(65),
      "01",
      "007 + 1",
      "12abc",
      "1..2",
      "(",
      "1 +",
    ]) {
      const res = validateExpression(bad);
      assert.equal(res.valid, false, `Expected invalid for: ${bad}`);
      assert.throws(() => parseExpression(bad));
    }
    assert.equal(evalExpression("0.5 + 0 + .5"), 1);
  });

  it("enforces max AST depth <= 6 and max nodes <= 32", () => {
    // Depth 6: -(-(-(-(-(1))))) -> 5 unaries + 1 literal = depth 6
    assert.equal(evalExpression("-(-(-(-(-(1)))))"), -1);
    // Depth 7 should fail
    assert.throws(() => parseExpression("-(-(-(-(-(-(1))))))"));

    // 17 literals + 16 binary '+' = 33 nodes > 32 -> should fail
    const manyTerms = Array.from({ length: 17 }, () => "1").join("+");
    assert.equal(manyTerms.length <= 64, true);
    assert.throws(() => parseExpression(manyTerms));
  });

  it("rejects literal zero divisors and returns 0 on runtime zero division", () => {
    assert.throws(() => parseExpression("steps / 0"));
    assert.throws(() => parseExpression("steps % 0"));
    assert.throws(() => parseExpression("steps / (2 - 2)"));
    assert.throws(() => parseExpression("steps / round(0.5)"));
    assert.throws(() => parseExpression("steps % (-5 % 3 - 1)"));
    assert.equal(evalExpression("steps / hour", { steps: 100, hour: 0 }), 0);
    assert.equal(evalExpression("steps % hour", { steps: 100, hour: 0 }), 0);
  });
});

describe("Cross-platform design projection", () => {
  const wearosDesign = {
    schemaVersion: 2,
    profileVersion: 1,
    target: "wearos-round-450",
    theme: "tide",
    aod: { enabled: true, maxOnPixelRatio: 0.18, dimColor: "#8A8A8A", pixelShift: true },
    layers: [
      {
        id: "bg",
        type: "image" as const,
        anchor: [0.5, 0.5],
        asset: "11111111-1111-1111-1111-111111111111",
        fit: "contain" as const,
        crop: [0, 0, 1, 1],
        size: 1,
      },
      {
        id: "clock",
        type: "time" as const,
        anchor: [0.5, 0.34],
        size: 0.17,
        color: "#FFFFFF",
        format: "HH:mm:ss" as const,
        aodVisible: true,
        aodStyle: "outline" as const,
      },
      {
        id: "day",
        type: "date" as const,
        anchor: [0.5, 0.53],
        size: 0.07,
        color: "#FFFFFF",
        format: "EEE dd" as const,
        aodVisible: true,
      },
      {
        id: "sec_hand",
        type: "hand" as const,
        anchor: [0.5, 0.5],
        unit: "second" as const,
        length: 0.4,
        width: 0.01,
        color: "#FF0000",
        aodVisible: true,
      },
      {
        id: "steps_expr",
        type: "metric" as const,
        anchor: [0.5, 0.68],
        binding: "calories" as const,
        expression: "round(calories * 1.1)",
        size: 0.06,
        color: "#4ADE80",
      },
      {
        id: "comp1",
        type: "complication" as const,
        anchor: [0.28, 0.5],
        slotId: 0,
        slotType: "SHORT_TEXT" as const,
        supportedTypes: ["SHORT_TEXT" as const],
        defaultProvider: "HEART_RATE" as const,
        size: 0.18,
        color: "#FFFFFF",
        backgroundColor: "#1F2937",
      },
      {
        id: "anim1",
        type: "animation" as const,
        anchor: [0.72, 0.5],
        frames: [
          "22222222-2222-2222-2222-222222222222",
          "33333333-3333-3333-3333-333333333333",
        ],
        fps: 4,
        loop: true,
        size: 0.2,
      },
    ],
  };

  it("projects Wear OS v2 to Garmin preserving complication, animation, expression, and enforcing AOD limits", () => {
    const { design, warnings } = projectDesignToPlatform(wearosDesign, "garmin");
    assert.equal(design.target, "garmin-round-454");
    assert.equal(design.schemaVersion, 2);
    assert.equal(design.aod?.maxOnPixelRatio, 0.1);
    const sec = design.layers.find((l) => l.id === "sec_hand");
    assert.equal(sec?.aodVisible, false);
    assert.ok(design.layers.some((l) => l.type === "complication"));
    assert.ok(design.layers.some((l) => l.type === "animation"));
    assert.equal(
      design.layers.find((l) => l.id === "steps_expr")?.expression,
      "round(calories * 1.1)",
    );
    assert.ok(warnings.some((w) => w.includes("maxOnPixelRatio")));
    assert.ok(warnings.some((w) => w.includes("Second hand")));
  });

  it("projects Garmin body_battery expression to Wear OS with fallback warning", () => {
    const garminWithBodyBattery = {
      schemaVersion: 2,
      profileVersion: 1,
      target: "garmin-round-454",
      theme: "tide",
      aod: { enabled: true, maxOnPixelRatio: 0.1 },
      layers: [
        {
          id: "bb",
          type: "metric" as const,
          anchor: [0.5, 0.7],
          binding: "battery_pct" as const,
          expression: "body_battery + 5",
          size: 0.07,
          color: "#FFFFFF",
        },
        {
          id: "comp_hr",
          type: "complication" as const,
          anchor: [0.5, 0.3],
          slotType: "SHORT_TEXT" as const,
          supportedTypes: ["SHORT_TEXT" as const],
          defaultProvider: "HEART_RATE" as const,
          color: "#FFFFFF",
        },
      ],
    };
    const { design, warnings } = projectDesignToPlatform(garminWithBodyBattery, "wearos");
    assert.equal(design.target, "wearos-round-450");
    assert.ok(warnings.some((w) => w.includes("body_battery")));
    assert.ok(warnings.some((w) => w.includes("HEART_RATE")));
  });

  it("projects v2 design to Huawei CFF v2 preserving rich layers, AOD, and platform warnings", () => {
    const { design, warnings } = projectDesignToPlatform(wearosDesign, "huawei");
    assert.equal(design.schemaVersion, 2);
    assert.equal(design.target, "huawei-round-pilot");
    assert.equal(design.aod?.enabled, true);
    assert.deepEqual(
      design.layers.map((l) => l.type),
      ["image", "time", "date", "hand", "metric", "complication", "animation"],
    );
    assert.equal(design.layers[0].fit, "contain");
    assert.equal(design.layers[1].format, "HH:mm:ss");
    assert.equal(design.layers[2].format, "EEE dd");
    const sec = design.layers.find((l) => l.id === "sec_hand");
    assert.equal(sec?.aodVisible, false);
    assert.ok(warnings.some((w) => w.includes("Second hand")));
    assert.ok(warnings.some((w) => w.includes("Complication")));
  });

  it("projects v2 design to Apple Photos CFF v2 keeping images under locked clock with AOD disabled", () => {
    const { design, warnings } = projectDesignToPlatform(wearosDesign, "apple");
    assert.equal(design.schemaVersion, 2);
    assert.equal(design.target, "apple-photos-pilot");
    assert.deepEqual(design.aod, { enabled: false });
    assert.equal(design.layers.length, 2);
    assert.equal(design.layers[0].type, "image");
    assert.equal(design.layers[0].fit, "contain");
    assert.equal(design.layers[0].aodVisible, undefined);
    assert.equal(design.layers[1].id, "clock");
    assert.equal(design.layers[1].locked, true);
    assert.ok(warnings.some((w) => w.includes("aod.enabled=False")));
    assert.ok(warnings.some((w) => w.includes("Dropped")));
  });

  it("projects an Apple Photos CFF v1 design to Apple without false clock drop warnings", () => {
    const appleDesign = {
      schemaVersion: 1,
      profileVersion: 1,
      target: "apple-photos-pilot",
      theme: "tide",
      layers: [
        {
          id: "bg",
          type: "image" as const,
          anchor: [0.5, 0.5],
          asset: "11111111-1111-1111-1111-111111111111",
          fit: "cover" as const,
          crop: [0, 0, 1, 1],
          size: 1,
        },
        {
          id: "clock",
          type: "time" as const,
          anchor: [0.5, 0.23],
          format: "HH:mm" as const,
          size: 0.16,
          color: "#FFFFFF",
          locked: true,
        },
      ],
    };
    const { design, warnings } = projectDesignToPlatform(appleDesign, "apple");
    assert.equal(design.target, "apple-photos-pilot");
    assert.equal(design.layers.length, 2);
    assert.equal(design.layers[1].id, "clock");
    assert.equal(design.layers[1].locked, true);
    assert.deepEqual(warnings, []);
  });

  it("preserves yyyy-MM-dd on v2 targets (Garmin and Huawei) and drops custom date on Apple Photos", () => {
    const fullDateDesign = {
      schemaVersion: 2,
      profileVersion: 1,
      target: "wearos-round-450",
      theme: "tide",
      aod: { enabled: true, maxOnPixelRatio: 0.1 },
      layers: [
        {
          id: "full_date",
          type: "date" as const,
          anchor: [0.5, 0.56],
          size: 0.06,
          color: "#FFFFFF",
          format: "yyyy-MM-dd" as const,
          aodVisible: true,
        },
      ],
    };
    const garmin = projectDesignToPlatform(fullDateDesign, "garmin");
    assert.equal(garmin.design.layers[0].format, "yyyy-MM-dd");

    const huawei = projectDesignToPlatform(fullDateDesign, "huawei");
    assert.equal(huawei.design.schemaVersion, 2);
    assert.equal(huawei.design.layers[0].format, "yyyy-MM-dd");

    const apple = projectDesignToPlatform(fullDateDesign, "apple");
    assert.equal(apple.design.layers.length, 1);
    assert.equal(apple.design.layers[0].id, "clock");
    assert.ok(apple.warnings.some((w) => w.includes("full_date")));
  });
});

describe("Preview calendar date parsing and formatting", () => {
  it("formats full ISO dates accurately including real weekday and leap years", () => {
    assert.deepEqual(parsePreviewDate("2026-12-27"), {
      year: 2026,
      month: 12,
      day: 27,
      weekday: "SUN",
      iso: "2026-12-27",
    });
    assert.equal(formatPreviewDate("2026-12-27", "yyyy-MM-dd"), "2026-12-27");
    assert.equal(formatPreviewDate("2026-12-27", "MM-dd"), "12-27");
    assert.equal(formatPreviewDate("2026-12-27", "EEE dd"), "SUN 27");
    assert.equal(formatPreviewDate("2026-12-27", "dd"), "27");

    assert.equal(formatPreviewDate("2024-02-29", "EEE dd"), "THU 29");
    assert.equal(formatPreviewDate("2024-02-29", "yyyy-MM-dd"), "2024-02-29");
  });

  it("supports legacy day-only strings and falls back safely on invalid dates", () => {
    assert.equal(formatPreviewDate("31", "dd"), "31");
    assert.equal(formatPreviewDate("31", "MM-dd"), "08-31");
    assert.equal(formatPreviewDate("31", "yyyy-MM-dd"), "2026-08-31");
    assert.equal(formatPreviewDate("", "yyyy-MM-dd"), "2026-08-28");
    assert.equal(formatPreviewDate("2026-02-30", "yyyy-MM-dd"), "2026-08-28");
  });
});

describe("Garmin MIP palette quantization & dithering", () => {
  function makeGradientData(w: number, h: number): Uint8ClampedArray {
    const data = new Uint8ClampedArray(w * h * 4);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const i = (y * w + x) * 4;
        data[i] = Math.round((x / Math.max(1, w - 1)) * 255);
        data[i + 1] = Math.round((y / Math.max(1, h - 1)) * 255);
        data[i + 2] = 128;
        data[i + 3] = 255;
      }
    }
    return data;
  }

  it("quantizes canvas pixels strictly to 64-color RGB 4x4x4 levels with dithering", () => {
    const w = 16;
    const h = 16;
    const data = makeGradientData(w, h);
    // Mark top-left pixel transparent to verify 1-bit alpha preservation
    data[3] = 40;
    const img = { data, width: w, height: h };
    const ctx = {
      canvas: { width: w, height: h },
      getImageData: () => img,
      putImageData: () => {},
    };
    quantizeCanvasForMip(ctx, 64, true);

    assert.equal(data[3], 0);
    const allowed = new Set([0, 85, 170, 255]);
    const distinct = new Set<string>();
    for (let i = 4; i < data.length; i += 4) {
      assert.equal(data[i + 3], 255);
      assert.ok(allowed.has(data[i]));
      assert.ok(allowed.has(data[i + 1]));
      assert.ok(allowed.has(data[i + 2]));
      distinct.add(`${data[i]},${data[i + 1]},${data[i + 2]}`);
    }
    assert.ok(distinct.size > 4);
  });

  it("quantizes canvas pixels strictly to 16-color palette and dithers gradients", () => {
    const w = 16;
    const h = 8;
    const dithered = makeGradientData(w, h);
    const flat = makeGradientData(w, h);

    quantizeCanvasForMip(
      {
        canvas: { width: w, height: h },
        getImageData: () => ({ data: dithered, width: w, height: h }),
        putImageData: () => {},
      },
      16,
      true,
    );
    quantizeCanvasForMip(
      {
        canvas: { width: w, height: h },
        getImageData: () => ({ data: flat, width: w, height: h }),
        putImageData: () => {},
      },
      16,
      false,
    );

    const paletteSet = new Set(MIP_PALETTE_16.map((c) => c.join(",")));
    let diffs = 0;
    for (let i = 0; i < dithered.length; i += 4) {
      const key = `${dithered[i]},${dithered[i + 1]},${dithered[i + 2]}`;
      assert.ok(paletteSet.has(key), `Unexpected 16-color pixel: ${key}`);
      if (
        dithered[i] !== flat[i] ||
        dithered[i + 1] !== flat[i + 1] ||
        dithered[i + 2] !== flat[i + 2]
      ) {
        diffs++;
      }
    }
    assert.ok(diffs > 0, "Expected Floyd-Steinberg dithering to alter gradient quantization");
  });
});
