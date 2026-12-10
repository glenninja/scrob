import assert from "node:assert/strict";
import test from "node:test";

import { dayAndTime, episodeText, justWatchedText, parseUtc, progress, remainingText, whenWatched } from "../src/mobile/format.ts";

// Friday 4 December 2026 at 20.30 in Stockholm (19.30 UTC).
const NOW = new Date("2026-12-04T19:30:00Z");

test("mobile: naive times from the backend are read as UTC", () => {
  assert.equal(parseUtc("2026-12-04T19:30:00").toISOString(), "2026-12-04T19:30:00.000Z");
  assert.equal(parseUtc("2026-12-04T19:30:00+00:00").toISOString(), "2026-12-04T19:30:00.000Z");
});

test("mobile: when something was watched, in Swedish time", () => {
  assert.equal(whenWatched("2026-12-04T18:00:00", NOW), "i dag");
  assert.equal(whenWatched("2026-12-03T23:30:00", NOW), "i dag"); // 00.30 Swedish time
  assert.equal(whenWatched("2026-12-03T20:00:00", NOW), "i går");
  assert.equal(whenWatched("2026-11-29T20:00:00", NOW), "i söndags");
  assert.equal(whenWatched("2026-11-20T20:00:00", NOW), "20 nov");
});

test("mobile: the eyebrow on Home", () => {
  assert.equal(dayAndTime(NOW), "Fredag kväll");
  assert.equal(dayAndTime(new Date("2026-12-05T07:00:00Z")), "Lördag morgon");
});

test("mobile: texts on the rating card and in Continue", () => {
  assert.equal(justWatchedText("season", 2, 2025, "2026-12-03T20:00:00", NOW), "Säsong 2, sedd klart i går");
  assert.equal(justWatchedText("movie", null, 2024, "2026-12-04T18:00:00", NOW), "Film från 2024, sedd i dag");
  assert.equal(episodeText(2, 5, "Harvest"), "Säsong 2, avsnitt 5: Harvest");
  assert.equal(episodeText(2, 5, "Episode 5"), "Säsong 2, avsnitt 5");
  assert.equal(episodeText(1, 1, null), "Säsong 1, avsnitt 1");
});

test("mobile: progress in the season", () => {
  assert.equal(progress(1, 10), 0);
  assert.equal(progress(6, 10), 0.5);
  assert.equal(progress(12, 10), 1);
  assert.equal(progress(null, 10), 0);
});

test("mobile: episodes left in the season", () => {
  assert.equal(remainingText(5, 10), "6 kvar");
  assert.equal(remainingText(10, 10), "sista");
  assert.equal(remainingText(null, 10), "");
});

test("mobile: dates work without Swedish locale data (small-icu in the omnibus image)", () => {
  const Original = Intl.DateTimeFormat;
  // As in the container: every language falls back to English.
  Intl.DateTimeFormat = function (_locale, opt) { return new Original("en-US", opt); };
  try {
    assert.equal(dayAndTime(NOW), "Fredag kväll");
    assert.equal(whenWatched("2026-11-28T20:00:00", NOW), "i lördags");
    assert.equal(whenWatched("2026-11-20T20:00:00", NOW), "20 nov");
  } finally {
    Intl.DateTimeFormat = Original;
  }
});

test("mobile: decimals, runtime and dates in Swedish", async () => {
  const { decimal, runtimeText, dateText, statusText, ratingSources } = await import("../src/mobile/format.ts");
  assert.equal(decimal(8.2), "8,2");
  assert.equal(decimal(9), "9");
  assert.equal(runtimeText(155), "2 h 35 min");
  assert.equal(runtimeText(120), "2 h");
  assert.equal(runtimeText(45), "45 min");
  assert.equal(runtimeText(null), "");
  assert.equal(dateText("2026-12-16"), "16 dec");
  assert.equal(dateText(null), "");
  assert.equal(statusText("jellyfin"), "I Jellyfin");
  assert.equal(statusText(null), "");
  assert.deepEqual(ratingSources({ imdb: 8.2, rt: 93, rt_audience: null }).map((k) => `${k.name} ${k.value}`), ["IMDb 8,2", "Kritiker 93 %"]);
  assert.equal(ratingSources({ imdb: 8, rt: null, rt_audience: null })[0].value, "8,0");
  assert.deepEqual(ratingSources({ imdb: 7, rt: 90, rt_audience: 80 }).map((k) => k.key), ["imdb", "rt", "audience"]);
  assert.deepEqual(ratingSources(null), []);
});

test("mobile: History – month, day headings and calendar", async () => {
  const { monthHeading, dayHeading, calendarCells, periodHeading } = await import("../src/mobile/format.ts");
  assert.equal(monthHeading("2026-11", NOW), "November");
  assert.equal(monthHeading("2025-03", NOW), "Mars 2025");
  assert.equal(dayHeading("2026-12-04", NOW), "I dag");
  assert.equal(dayHeading("2026-12-03", NOW), "I går");
  assert.equal(dayHeading("2026-11-22", NOW), "Söndag 22 nov");
  // Five weeks ending on a Friday: the cells after the Friday are empty.
  const cells = calendarCells("2026-11-02", "2026-12-04");
  assert.equal(cells.length, 35);
  assert.equal(cells[0], "2026-11-02");
  assert.equal(cells[32], "2026-12-04");
  assert.deepEqual(cells.slice(33), [null, null]);
  assert.equal(periodHeading("2026-11-02", "2026-12-04", NOW), "2 nov – 4 dec");
  assert.equal(periodHeading("2025-12-01", "2026-01-04", NOW), "1 dec 2025 – 4 jan");
});

test("mobile: English – when watched, eyebrow and card texts", () => {
  assert.equal(whenWatched("2026-12-04T18:00:00", NOW, "en"), "today");
  assert.equal(whenWatched("2026-12-03T20:00:00", NOW, "en"), "yesterday");
  assert.equal(whenWatched("2026-11-29T20:00:00", NOW, "en"), "on Sunday");
  assert.equal(whenWatched("2026-11-20T20:00:00", NOW, "en"), "20 Nov");
  assert.equal(dayAndTime(NOW, "en"), "Friday evening");
  assert.equal(dayAndTime(new Date("2026-12-05T07:00:00Z"), "en"), "Saturday morning");
  assert.equal(justWatchedText("season", 2, 2025, "2026-12-03T20:00:00", NOW, "en"), "Season 2, finished yesterday");
  assert.equal(justWatchedText("movie", null, 2024, "2026-12-04T18:00:00", NOW, "en"), "Movie from 2024, watched today");
  assert.equal(justWatchedText("movie", null, null, "2026-11-28T20:00:00", NOW, "en"), "Movie, watched on Saturday");
  assert.equal(episodeText(2, 5, "Harvest", "en"), "Season 2, episode 5: Harvest");
  assert.equal(episodeText(2, 5, "Avsnitt 5", "en"), "Season 2, episode 5");
  assert.equal(remainingText(5, 10, "en"), "6 left");
  assert.equal(remainingText(10, 10, "en"), "last");
});

test("mobile: English works without locale data too", () => {
  const Original = Intl.DateTimeFormat;
  Intl.DateTimeFormat = function (_locale, opt) { return new Original("en-US", opt); };
  try {
    assert.equal(dayAndTime(NOW, "en"), "Friday evening");
    assert.equal(whenWatched("2026-11-20T20:00:00", NOW, "en"), "20 Nov");
  } finally {
    Intl.DateTimeFormat = Original;
  }
});

test("mobile: English – decimals, runtime, status, dates and rating sources", async () => {
  const { decimal, runtimeText, dateText, statusText, ratingSources } = await import("../src/mobile/format.ts");
  assert.equal(decimal(8.2, undefined, "en"), "8.2");
  assert.equal(decimal(9, undefined, "en"), "9");
  assert.equal(decimal(8.25, 2, "en"), "8.25");
  assert.equal(decimal(8.25, 2), "8,25");
  assert.equal(runtimeText(155, "en"), "2 h 35 min");
  assert.equal(dateText("2026-12-16", "en"), "16 Dec");
  assert.equal(dateText(null, "en"), "");
  assert.equal(statusText("jellyfin", "en"), "In Jellyfin");
  assert.equal(statusText("downloading", "en"), "Downloading");
  assert.equal(statusText("requested", "en"), "Requested");
  assert.equal(statusText("missing", "en"), "");
  assert.equal(statusText("toString"), "");
  const en = ratingSources({ imdb: 8.2, rt: 93, rt_audience: 80 }, "en");
  assert.deepEqual(en.map((k) => `${k.name} ${k.value}`), ["IMDb 8.2", "Critics 93%", "Audience 80%"]);
  assert.equal(en[0].label, "IMDb 8.2 out of 10");
  assert.equal(en[1].label, "Rotten Tomatoes critics 93 percent");
  const sv = ratingSources({ imdb: 8.2, rt: 93, rt_audience: 80 });
  assert.deepEqual(sv.map((k) => k.label), ["IMDb 8,2 av 10", "Rotten Tomatoes kritiker 93 procent", "Rotten Tomatoes publik 80 procent"]);
});

test("mobile: English – History headings", async () => {
  const { monthHeading, dayHeading, periodHeading } = await import("../src/mobile/format.ts");
  assert.equal(monthHeading("2026-11", NOW, "en"), "November");
  assert.equal(monthHeading("2025-03", NOW, "en"), "March 2025");
  assert.equal(dayHeading("2026-12-04", NOW, "en"), "Today");
  assert.equal(dayHeading("2026-12-03", NOW, "en"), "Yesterday");
  assert.equal(dayHeading("2026-11-22", NOW, "en"), "Sunday 22 Nov");
  assert.equal(periodHeading("2026-11-02", "2026-12-04", NOW, "en"), "2 Nov – 4 Dec");
  assert.equal(periodHeading("2025-12-01", "2026-01-04", NOW, "en"), "1 Dec 2025 – 4 Jan");
});
