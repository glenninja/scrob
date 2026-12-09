import assert from "node:assert/strict";
import test from "node:test";

import { TABS, activeTab } from "../src/mobile/tabs.ts";

test("mobile: four tabs in the right order with Home first", () => {
  assert.deepEqual(TABS.map((t) => t.name), ["Hem", "Utforska", "Hyllan", "Historik"]);
});

test("mobile: active tab follows the path", () => {
  assert.equal(activeTab("/m"), "home");
  assert.equal(activeTab("/m/"), "home");
  assert.equal(activeTab("/m/explore"), "explore");
  assert.equal(activeTab("/m/shelf/"), "shelf");
  assert.equal(activeTab("/m/history/2026/12"), "history");
});

test("mobile: no tab is highlighted outside the tabs", () => {
  assert.equal(activeTab("/m/settings"), null);
  assert.equal(activeTab("/m/explorer"), null);
  assert.equal(activeTab("/"), null);
  assert.equal(activeTab("/history"), null);
});
