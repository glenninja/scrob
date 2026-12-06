import assert from "node:assert/strict";
import test from "node:test";

import { avsnittText, dagOchTid, forlopp, kvarText, narSett, nyssSettText, tolkaUtc } from "../src/mobil/format.ts";

// Fredag 4 december 2026 kl. 20.30 i Stockholm (19.30 UTC).
const NU = new Date("2026-12-04T19:30:00Z");

test("mobil: naiva tider från backend tolkas som UTC", () => {
  assert.equal(tolkaUtc("2026-12-04T19:30:00").toISOString(), "2026-12-04T19:30:00.000Z");
  assert.equal(tolkaUtc("2026-12-04T19:30:00+00:00").toISOString(), "2026-12-04T19:30:00.000Z");
});

test("mobil: när något sågs, i svensk tid", () => {
  assert.equal(narSett("2026-12-04T18:00:00", NU), "i dag");
  assert.equal(narSett("2026-12-03T23:30:00", NU), "i dag"); // 00.30 svensk tid
  assert.equal(narSett("2026-12-03T20:00:00", NU), "i går");
  assert.equal(narSett("2026-11-29T20:00:00", NU), "i söndags");
  assert.equal(narSett("2026-11-20T20:00:00", NU), "20 nov");
});

test("mobil: överraden på Hem", () => {
  assert.equal(dagOchTid(NU), "Fredag kväll");
  assert.equal(dagOchTid(new Date("2026-12-05T07:00:00Z")), "Lördag morgon");
});

test("mobil: texter på betygskortet och i Fortsätt", () => {
  assert.equal(nyssSettText("sasong", 2, 2025, "2026-12-03T20:00:00", NU), "Säsong 2, sedd klart i går");
  assert.equal(nyssSettText("film", null, 2024, "2026-12-04T18:00:00", NU), "Film från 2024, sedd i dag");
  assert.equal(avsnittText(2, 5, "Harvest"), "Säsong 2, avsnitt 5: Harvest");
  assert.equal(avsnittText(2, 5, "Episode 5"), "Säsong 2, avsnitt 5");
  assert.equal(avsnittText(1, 1, null), "Säsong 1, avsnitt 1");
});

test("mobil: förlopp i säsongen", () => {
  assert.equal(forlopp(1, 10), 0);
  assert.equal(forlopp(6, 10), 0.5);
  assert.equal(forlopp(12, 10), 1);
  assert.equal(forlopp(null, 10), 0);
});

test("mobil: avsnitt kvar i säsongen", () => {
  assert.equal(kvarText(5, 10), "6 kvar");
  assert.equal(kvarText(10, 10), "sista");
  assert.equal(kvarText(null, 10), "");
});

test("mobil: datum fungerar utan svenska lokaldata (small-icu i omnibus-avbilden)", () => {
  const Original = Intl.DateTimeFormat;
  // Som i containern: alla språk faller tillbaka till engelska.
  Intl.DateTimeFormat = function (_sprak, opt) { return new Original("en-US", opt); };
  try {
    assert.equal(dagOchTid(NU), "Fredag kväll");
    assert.equal(narSett("2026-11-28T20:00:00", NU), "i lördags");
    assert.equal(narSett("2026-11-20T20:00:00", NU), "20 nov");
  } finally {
    Intl.DateTimeFormat = Original;
  }
});

test("mobil: decimaltal, längd och datum på svenska", async () => {
  const { decimal, langdText, datumText, statusText, kallor } = await import("../src/mobil/format.ts");
  assert.equal(decimal(8.2), "8,2");
  assert.equal(decimal(9), "9");
  assert.equal(langdText(155), "2 h 35 min");
  assert.equal(langdText(120), "2 h");
  assert.equal(langdText(45), "45 min");
  assert.equal(langdText(null), "");
  assert.equal(datumText("2026-12-16"), "16 dec");
  assert.equal(datumText(null), "");
  assert.equal(statusText("jellyfin"), "I Jellyfin");
  assert.equal(statusText(null), "");
  assert.deepEqual(kallor({ imdb: 8.2, rt: 93, rt_publik: null }).map((k) => `${k.namn} ${k.varde}`), ["IMDb 8,2", "Kritiker 93 %"]);
  assert.equal(kallor({ imdb: 8, rt: null, rt_publik: null })[0].varde, "8,0");
  assert.deepEqual(kallor({ imdb: 7, rt: 90, rt_publik: 80 }).map((k) => k.nyckel), ["imdb", "rt", "publik"]);
  assert.deepEqual(kallor(null), []);
});

test("mobil: Historik – månad, dagrubriker och kalender", async () => {
  const { manadRubrik, dagRubrik, kalenderCeller, periodRubrik } = await import("../src/mobil/format.ts");
  assert.equal(manadRubrik("2026-11", NU), "November");
  assert.equal(manadRubrik("2025-03", NU), "Mars 2025");
  assert.equal(dagRubrik("2026-12-04", NU), "I dag");
  assert.equal(dagRubrik("2026-12-03", NU), "I går");
  assert.equal(dagRubrik("2026-11-22", NU), "Söndag 22 nov");
  // Fem veckor som slutar en fredag: rutorna efter fredagen är tomma.
  const celler = kalenderCeller("2026-11-02", "2026-12-04");
  assert.equal(celler.length, 35);
  assert.equal(celler[0], "2026-11-02");
  assert.equal(celler[32], "2026-12-04");
  assert.deepEqual(celler.slice(33), [null, null]);
  assert.equal(periodRubrik("2026-11-02", "2026-12-04", NU), "2 nov – 4 dec");
  assert.equal(periodRubrik("2025-12-01", "2026-01-04", NU), "1 dec 2025 – 4 jan");
});
