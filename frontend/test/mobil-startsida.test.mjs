import assert from "node:assert/strict";
import test from "node:test";

import { KLASSISK_COOKIE, mobilStart } from "../src/mobil/startsida.ts";

function kakor(varden = {}) {
  const k = { ...varden, raderade: [] };
  return {
    get: (n) => (n in k ? { value: k[n] } : undefined),
    delete: (n) => { delete k[n]; k.raderade.push(n); },
    k,
  };
}

test("mobil: inloggad på / skickas till /m", () => {
  assert.equal(mobilStart("/", kakor(), true), "/m");
});

test("mobil: utloggad skickas inte vidare", () => {
  assert.equal(mobilStart("/", kakor(), false), null);
});

test("mobil: andra sidor rörs inte", () => {
  assert.equal(mobilStart("/history", kakor(), true), null);
  assert.equal(mobilStart("/m/utforska", kakor(), true), null);
});

test("mobil: gamla Scrob visas så länge cookien finns, /m tar bort den", () => {
  const c = kakor({ [KLASSISK_COOKIE]: "1" });
  assert.equal(mobilStart("/", c, true), null);
  assert.equal(mobilStart("/m", c, true), null);
  assert.deepEqual(c.k.raderade, [KLASSISK_COOKIE]);
  assert.equal(mobilStart("/", c, true), "/m");
});
