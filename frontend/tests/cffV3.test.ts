import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  evalCondV3,
  evalExprV3,
  formatDateV3,
  formatTimeV3,
  resolveColorRef,
  resolvePalette,
  type CffV3Design,
} from "../src/studio/cffV3.ts";

describe("CFF v3 frontend expression engine and formatting", () => {
  it("evaluates comparisons, logical operators, ternary, and clamp", () => {
    const ctx = { notification_count: 2, alarm_count: 0, bluetooth_connected: 1, battery_pct: 50 };
    assert.equal(evalExprV3("notification_count > 0 ? 1.0 : 0.28", ctx), 1.0);
    assert.equal(evalExprV3("alarm_count > 0 ? 1.0 : 0.28", ctx), 0.28);
    assert.equal(evalExprV3("bluetooth_connected > 0 && battery_pct >= 50 ? 1 : 0", ctx), 1);
    assert.equal(evalExprV3("clamp(battery_pct / 100, 0, 1)", ctx), 0.5);
    assert.equal(evalCondV3("notification_count > 0", ctx), true);
    assert.equal(evalCondV3("alarm_count > 0", ctx), false);
  });

  it("formats Pip-Boy time (:ss, HH:mm) and uppercase MMM d dates", () => {
    assert.equal(formatTimeV3("16:56:37", "HH:mm", false), "16:56");
    assert.equal(formatTimeV3("16:56:37", ":ss", false), ":37");
    assert.equal(formatTimeV3("16:56:37", ":ss", true), "");
    assert.equal(formatDateV3("2026-01-07", "MMM d", true), "JAN 7");
    assert.equal(formatDateV3("2026-12-28", "MMM dd", true), "DEC 28");
  });

  it("resolves palette tokens across presets", () => {
    const design: CffV3Design = {
      schemaVersion: 3,
      profileVersion: 1,
      target: "wearos-round-450",
      palettes: {
        default: "pipboy_green",
        presets: {
          pipboy_green: { accent: "#18FF6D", bg: "#021208" },
          new_vegas_amber: { accent: "#FFB627", bg: "#150D02" },
        },
      },
      aod: { enabled: true },
      nodes: [],
    };
    const g = resolvePalette(design);
    assert.equal(resolveColorRef("$accent", g), "#18FF6D");
    const a = resolvePalette(design, "new_vegas_amber");
    assert.equal(resolveColorRef("$accent", a), "#FFB627");
  });
});
