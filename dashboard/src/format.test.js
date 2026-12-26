import assert from "node:assert/strict";
import test from "node:test";
import { band, bucket, day, duration, niceTicks, number, percent, rollingMean } from "./format.js";

test("missing values are a dash, never a number", () => {
  for (const f of [number, percent, duration]) assert.equal(f(null), "—");
  assert.equal(number(0), "0");
});

test("score bands match the glow LED", () => {
  assert.deepEqual([70, 69.9, 40, 39.9, 0, null].map(s => band(s).name),
    ["Good", "Fair", "Fair", "Poor", "Poor", "No score"]);
});

test("duration rounds to minutes before splitting", () => {
  assert.equal(duration(7.2), "7h 12m");
  assert.equal(duration(6.9999), "7h 00m");
});

test("a night keeps its calendar date in every time zone", () => {
  assert.equal(day("2026-06-09"), "9 Jun");
});

test("bucket averages readings and keeps gaps as null", () => {
  const rows = [
    { timestamp: "2026-06-09T22:00:00Z", co2: 600 },
    { timestamp: "2026-06-09T22:01:00Z", co2: 800 },
    { timestamp: "2026-06-09T22:12:00Z", co2: 900 },
  ];
  assert.deepEqual(bucket(rows, ["co2"]).map(p => p.co2), [700, null, 900]);
  assert.deepEqual(bucket([], ["co2"]), []);
});

test("rolling mean ignores nights without a score", () => {
  assert.equal(rollingMean([60, null, 80, 100], 4)[3], 80);
  assert.equal(rollingMean([60, 70, 80], 3)[2], 70);
});

test("axis ticks are round and cover the data", () => {
  assert.deepEqual(niceTicks([18.7, 21.25]), [18, 19, 20, 21, 22]);
  assert.deepEqual(niceTicks([420, 1040, 1000]), [400, 600, 800, 1000, 1200]);
  assert.ok(niceTicks([65, 65]).length >= 2);
});
