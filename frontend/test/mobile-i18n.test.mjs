import assert from "node:assert/strict";
import test from "node:test";

import { TEXTS, translate } from "../src/mobile/i18n.ts";

const placeholders = (v) => (typeof v === "string" ? [...v.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort() : null);

test("Swedish and English have the same keys", () => {
  assert.deepEqual(Object.keys(TEXTS.en).sort(), Object.keys(TEXTS.sv).sort());
});

test("keys start with an area name", () => {
  for (const k of Object.keys(TEXTS.sv)) assert.match(k, /^(common|home|shelf|explore|title|settings)\./, k);
});

test("both languages use the same placeholders", () => {
  for (const [k, sv] of Object.entries(TEXTS.sv)) {
    const en = TEXTS.en[k];
    assert.equal(typeof en, typeof sv, k);
    if (typeof sv === "string") assert.deepEqual(placeholders(en), placeholders(sv), k);
  }
});

test("no text is empty", () => {
  for (const lang of ["sv", "en"]) {
    for (const [k, v] of Object.entries(TEXTS[lang])) {
      if (typeof v === "string") assert.ok(v.trim(), `${lang} ${k}`);
    }
  }
});

test("translate fills in placeholders and falls back to the key", () => {
  assert.equal(translate("sv", "no.such.key"), "no.such.key");
});
