import assert from "node:assert/strict";
import test from "node:test";

import { FLIKAR, aktivFlik } from "../src/mobil/flikar.ts";

test("mobil: fyra flikar i rätt ordning med Hem först", () => {
  assert.deepEqual(FLIKAR.map((f) => f.namn), ["Hem", "Utforska", "Hyllan", "Historik"]);
});

test("mobil: aktiv flik följer sökvägen", () => {
  assert.equal(aktivFlik("/m"), "hem");
  assert.equal(aktivFlik("/m/"), "hem");
  assert.equal(aktivFlik("/m/utforska"), "utforska");
  assert.equal(aktivFlik("/m/hyllan/"), "hyllan");
  assert.equal(aktivFlik("/m/historik/2026/12"), "historik");
});

test("mobil: ingen flik markeras utanför flikarna", () => {
  assert.equal(aktivFlik("/m/installningar"), null);
  assert.equal(aktivFlik("/m/utforskare"), null);
  assert.equal(aktivFlik("/"), null);
  assert.equal(aktivFlik("/history"), null);
});
