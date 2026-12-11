import assert from "node:assert/strict";
import test from "node:test";

import { loginAddress, mobileStart, newAddress } from "../src/mobile/startPage.ts";

function cookies(values = {}) {
  const k = { ...values };
  const deleted = [];
  return {
    get: (n) => (n in k ? { value: k[n] } : undefined),
    set: (n, v) => { k[n] = v; },
    delete: (n) => { delete k[n]; deleted.push(n); },
    k,
    deleted,
  };
}

test("mobile: logged in on / is sent to /m", () => {
  assert.deepEqual(mobileStart("/", cookies(), true), { location: "/m", status: 302 });
});

test("mobile: logged out is not sent on (the middleware sends to the login)", () => {
  assert.equal(mobileStart("/", cookies(), false), null);
});

test("mobile: every page outside /m leads to /m when logged in", () => {
  for (const p of ["/history", "/settings", "/connections", "/admin", "/movies/603", "/login", "/register", "/m/login", "/m/welcome"]) {
    assert.deepEqual(mobileStart(p, cookies(), true), { location: "/m", status: 302 }, p);
  }
  assert.equal(mobileStart("/m/explore", cookies(), true), null);
  assert.equal(mobileStart("/m", cookies(), true), null);
});

test("mobile: api, logout and files pass through", () => {
  for (const p of ["/api/proxy/mobile/home", "/logout", "/sw.js", "/mobil/icon-180.png", "/_astro/x.js", "/site.webmanifest"]) {
    assert.equal(mobileStart(p, cookies(), true), null, p);
    assert.equal(mobileStart(p, cookies(), false), null, p);
  }
});

test("mobile: the old login pages lead to /m/login when logged out", () => {
  assert.deepEqual(mobileStart("/login", cookies(), false), { location: "/m/login", status: 302 });
  assert.deepEqual(mobileStart("/register", cookies(), false), { location: "/m/login", status: 302 });
  assert.equal(mobileStart("/login?next=%2Fm%2Fshelf", cookies(), false).location, "/m/login?next=%2Fm%2Fshelf");
  assert.equal(mobileStart("/m/login", cookies(), false), null);
});

test("mobile: cookies from classic Scrob are removed", () => {
  const c = cookies({ scrob_classic: "1", scrob_klassisk: "1" });
  assert.equal(mobileStart("/m", c, true), null);
  assert.deepEqual(c.deleted.sort(), ["scrob_classic", "scrob_klassisk"]);
});

test("mobile: old page addresses are redirected permanently", () => {
  const r = (u) => mobileStart(u, cookies(), true);
  assert.deepEqual(r("/m/hyllan"), { location: "/m/shelf", status: 308 });
  assert.equal(r("/m/hyllan?visa=att-se").location, "/m/shelf?show=watchlist");
  assert.equal(r("/m/utforska/").location, "/m/explore");
  assert.equal(r("/m/historik?vy=sett").location, "/m/history?view=watched");
  assert.equal(r("/m/historik?till=2026-11-02").location, "/m/history?until=2026-11-02");
  assert.equal(r("/m/sok?q=dune").location, "/m/search?q=dune");
  assert.equal(r("/m/installningar").location, "/m/settings");
  assert.equal(r("/m/klassisk").location, "/m");
  assert.equal(r("/m/classic").location, "/m");
  assert.equal(r("/m/titel/film/603").location, "/m/title/movie/603");
  assert.equal(r("/m/titel/serie/1399?varfor=Eftersom%20du").location, "/m/title/series/1399?reason=Eftersom+du");
  assert.equal(r("/m/titel/film/603/mer").location, "/m/title/movie/603/more");
  assert.equal(newAddress("/m/titel/bok/1"), null);
  assert.equal(newAddress("/m/shelf"), null);
  // The address is moved whether or not anyone is logged in.
  assert.equal(mobileStart("/m/hyllan", cookies(), false).location, "/m/shelf");
});

test("mobile: old cookies move to the new names once", () => {
  const c = cookies({ mobil_tema: "biograf", mobil_kallor: "imdb,publik" });
  assert.equal(mobileStart("/m/explore", c, true), null);
  assert.deepEqual(c.k, { mobile_theme: "cinema", mobile_sources: "imdb,audience" });
  assert.deepEqual(c.deleted.sort(), ["mobil_kallor", "mobil_tema"]);

  // A new cookie that already exists wins; the old one is only removed.
  const d = cookies({ mobile_theme: "scrob", mobil_tema: "biograf", mobil_kallor: "-" });
  mobileStart("/m", d, true);
  assert.deepEqual(d.k, { mobile_theme: "scrob", mobile_sources: "-" });
});

test("mobile: the login remembers the page under /m", () => {
  assert.equal(loginAddress("/m/shelf", "?show=watchlist"), "/m/login?next=%2Fm%2Fshelf%3Fshow%3Dwatchlist");
  assert.equal(loginAddress("/"), "/m/login");
  assert.equal(loginAddress("/movies"), "/m/login");
  assert.equal(loginAddress("/m/login"), "/m/login");
});
