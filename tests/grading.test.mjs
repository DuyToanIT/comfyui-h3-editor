import test from "node:test";
import assert from "node:assert/strict";
import {
  GRADE_DEFAULTS,
  activeLut,
  buildPreviewPayload,
  compactGradeForProject,
  formatGradeValue,
  gradeFingerprint,
  isGradeActive,
  isGradeNeutral,
  normalizeGrade,
  summarizeGrade,
} from "../editor/grading.js";

test("old project without grade and neutral grade are detected as inactive", () => {
  assert.equal(isGradeActive(undefined), false);
  assert.equal(isGradeActive(null), false);
  assert.equal(isGradeNeutral(undefined), true);
  assert.equal(isGradeActive(GRADE_DEFAULTS), false);
  assert.equal(summarizeGrade(undefined), "");
  assert.equal(compactGradeForProject(GRADE_DEFAULTS), null);
});

test("normalizeGrade clamps values, validates lut_id, and preserves uploaded LUTs", () => {
  const lut = { id: "lut_abcd1234", name: "Kodak 2383", file: "lut_abcd1234.cube", subfolder: "h3take_projects/p/luts", kind: "3d", size: 33 };
  const normalized = normalizeGrade({
    enabled: true,
    exposure: 5,
    contrast: -5,
    grain: 0.4,
    grain_size: "coarse",
    lut_id: "lut_abcd1234",
    lut_strength: 0.75,
    luts: [lut],
  });
  assert.equal(normalized.exposure, 2);
  assert.equal(normalized.contrast, -1);
  assert.equal(normalized.grain, 0.4);
  assert.equal(normalized.grain_size, "coarse");
  assert.equal(normalized.lut_id, "lut_abcd1234");
  assert.equal(activeLut(normalized).name, "Kodak 2383");
  assert.equal(isGradeActive(normalized), true);
  assert.equal(summarizeGrade(normalized), "color adjustments, LUT Kodak 2383 (75%), film grain");

  // Unknown lut_id is cleared cleanly.
  const stale = normalizeGrade({ lut_id: "lut_gone", luts: [lut] });
  assert.equal(stale.lut_id, null);
  assert.equal(isGradeNeutral(stale), true);
  // Uploaded LUTs still survive compactGradeForProject even when sliders are neutral.
  assert.notEqual(compactGradeForProject(stale), null);
  assert.equal(compactGradeForProject(stale).luts.length, 1);

  // Disabled grade is inactive even with adjustments set.
  assert.equal(isGradeActive({ ...normalized, enabled: false }), false);
  assert.equal(summarizeGrade({ ...normalized, enabled: false }), "");

  // LUT at 0 strength with neutral sliders is neutral/inactive.
  const zeroLut = normalizeGrade({ lut_id: "lut_abcd1234", lut_strength: 0, luts: [lut] });
  assert.equal(isGradeNeutral(zeroLut), true);
  assert.equal(isGradeActive(zeroLut), false);
});

test("formatGradeValue and gradeFingerprint produce crisp display values and stale detection", () => {
  assert.equal(formatGradeValue("exposure", 0), "0.00 EV");
  assert.equal(formatGradeValue("exposure", 0.35), "+0.35 EV");
  assert.equal(formatGradeValue("exposure", -0.5), "-0.50 EV");
  assert.equal(formatGradeValue("contrast", 0.2), "+20%");
  assert.equal(formatGradeValue("contrast", -0.15), "-15%");
  assert.equal(formatGradeValue("contrast", 0), "0");
  assert.equal(formatGradeValue("grain", 0.4), "40%");
  assert.equal(formatGradeValue("lut_strength", 0.8), "80%");

  const fpA = gradeFingerprint({ exposure: 0.2 });
  const fpB = gradeFingerprint({ exposure: 0.25 });
  assert.notEqual(fpA, fpB);
});

test("buildPreviewPayload shapes frame, clip, source-clip, and marked-range preview requests", () => {
  const framePayload = buildPreviewPayload({
    mode: "frame",
    frame: 17.4,
    grade: { exposure: 0.3, grain: 0.1 },
  });
  assert.equal(framePayload.mode, "frame");
  assert.equal(framePayload.frame, 17);
  assert.equal(framePayload.compare, true);
  assert.equal(framePayload.grade.exposure, 0.3);
  assert.equal("range" in framePayload, false);

  const rangePayload = buildPreviewPayload({
    mode: "clip",
    frame: 10,
    range: { a: 12, b: 60 },
    grade: { contrast: 0.2 },
  });
  assert.equal(rangePayload.mode, "clip");
  assert.equal(rangePayload.compare, false);
  assert.deepEqual(rangePayload.range, { from: 12, to: 60 });

  const clipPayload = buildPreviewPayload({
    mode: "frame",
    frame: 5,
    clipId: "c1234567",
    grade: null,
  });
  assert.equal(clipPayload.clip_id, "c1234567");
  assert.equal(clipPayload.grade, null);
});
