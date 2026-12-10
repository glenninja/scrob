// Scrob Mobile – Home in the browser: rating, skip, swipe to hide and Undo.
// Runs on every astro:page-load (ClientRouter) but only does something on Home.
import { showToast } from "../toast";
import { t } from "../i18n";

type Body = Record<string, unknown>;

async function call(method: string, path: string, body?: Body): Promise<void> {
  const res = await fetch(`/api/proxy${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  if (!res.ok) throw new Error(`${method} ${path}: ${res.status}`);
}

function queryString(o: Record<string, unknown>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(o)) if (v !== null && v !== undefined) p.set(k, String(v));
  return p.toString();
}

const reduceMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const wait = (ms: number) => new Promise((r) => setTimeout(r, reduceMotion() ? 0 : ms));

// ── Just Watched ─────────────────────────────────────────────────────────────

function initJustWatched(section: HTMLElement): void {
  const cards = [...section.querySelectorAll<HTMLElement>("[data-card]")];
  const total = cards.length;
  const counter = section.querySelector<HTMLElement>("[data-counter]");
  let busy = false;

  function showCurrent(animate: boolean): void {
    const remaining = cards.filter((c) => !c.dataset.done);
    const active = remaining[0];
    cards.forEach((c) => (c.hidden = c !== active));
    if (counter) {
      counter.textContent = active && total > 1 ? t("home.justWatched.counter", { n: total - remaining.length + 1, total }) : "";
      counter.hidden = !counter.textContent;
    }
    if (!active) {
      let allDone = section.querySelector<HTMLElement>("[data-all-done]");
      if (!allDone) {
        allDone = document.createElement("p");
        allDone.dataset.allDone = "";
        allDone.className = "just-watched-done";
        allDone.textContent = t("home.justWatched.allDone");
        section.append(allDone);
      }
      allDone.hidden = false;
      return;
    }
    section.querySelector<HTMLElement>("[data-all-done]")?.setAttribute("hidden", "");
    active.querySelectorAll<HTMLButtonElement>("button").forEach((b) => {
      b.disabled = false;
      b.removeAttribute("aria-pressed");
    });
    if (animate) {
      active.classList.remove("out", "in");
      void active.offsetWidth;
      active.classList.add("in");
    }
  }

  async function leave(c: HTMLElement): Promise<void> {
    c.classList.add("out");
    await wait(300);
    c.classList.remove("out");
    c.dataset.done = "1";
    showCurrent(true);
  }

  function restore(c: HTMLElement): void {
    delete c.dataset.done;
    // Put the card back first in the queue.
    cards.splice(cards.indexOf(c), 1);
    cards.unshift(c);
    c.parentElement?.insertBefore(c, cards[1] ?? null);
    showCurrent(true);
  }

  async function rate(c: HTMLElement, button: HTMLButtonElement): Promise<void> {
    const name = c.dataset.name ?? "";
    const target = JSON.parse(c.dataset.ratingTarget ?? "{}") as Body;
    const rating = Number(button.dataset.rating);
    busy = true;
    button.setAttribute("aria-pressed", "true");
    c.querySelectorAll<HTMLButtonElement>("button").forEach((b) => (b.disabled = true));
    try {
      await call("POST", "/ratings", { ...target, rating });
    } catch {
      busy = false;
      showCurrent(false);
      showToast(t("home.justWatched.rateFailed"));
      return;
    }
    await wait(220);
    await leave(c);
    busy = false;
    const movie = target.media_type === "movie";
    showToast(t("home.justWatched.rated", { name, rating }), async () => {
      try {
        await call("DELETE", `/ratings?${queryString({
          media_type: target.media_type,
          media_id: movie ? target.media_id : undefined,
          tmdb_id: movie ? undefined : target.tmdb_id,
          tvdb_id: movie ? undefined : target.tvdb_id,
          season_number: target.season_number,
        })}`);
        restore(c);
      } catch {
        showToast(t("home.justWatched.undoRatingFailed"));
      }
    });
  }

  async function skip(c: HTMLElement): Promise<void> {
    const name = c.dataset.name ?? "";
    const key = c.dataset.key!;
    busy = true;
    try {
      await call("POST", "/mobile/rating-queue/skip", { key });
    } catch {
      busy = false;
      showToast(t("home.justWatched.skipFailed"));
      return;
    }
    await leave(c);
    busy = false;
    showToast(t("home.justWatched.skipped", { name }), async () => {
      try {
        await call("DELETE", `/mobile/rating-queue/skip?${queryString({ key })}`);
        restore(c);
      } catch {
        showToast(t("home.undoFailed"));
      }
    });
  }

  section.addEventListener("click", (e) => {
    const button = (e.target as Element).closest<HTMLButtonElement>("button");
    const c = button?.closest<HTMLElement>("[data-card]");
    if (!button || !c || busy) return;
    if (button.dataset.rating) void rate(c, button);
    else if (button.hasAttribute("data-skip")) void skip(c);
  });
}

// ── Continue: swipe left to hide ─────────────────────────────────────────────

const THRESHOLD = 0.35; // share of the row's width that is enough to hide it

async function hide(row: HTMLElement): Promise<void> {
  const showId = Number(row.dataset.showId);
  const name = row.dataset.name ?? "";
  const front = row.querySelector<HTMLElement>(".front")!;
  front.style.transform = "translateX(-100%)";
  try {
    await call("POST", "/history/next-up/hide", { show_id: showId });
  } catch {
    front.style.transform = "";
    showToast(t("home.continue.hideFailed"));
    return;
  }
  await wait(200);
  row.style.height = `${row.offsetHeight}px`;
  void row.offsetHeight;
  row.classList.add("collapsing");
  row.style.height = "0px";
  await wait(260);
  row.hidden = true;
  showToast(t("home.continue.hidden", { name }), async () => {
    try {
      await call("DELETE", `/history/next-up/hide?${queryString({ show_id: showId })}`);
      row.hidden = false;
      row.classList.remove("collapsing");
      row.style.height = "";
      front.style.transform = "";
    } catch {
      showToast(t("home.undoFailed"));
    }
  });
}

function initSwipe(list: HTMLElement): void {
  list.querySelectorAll<HTMLElement>("[data-row]").forEach((row) => {
    const front = row.querySelector<HTMLElement>(".front")!;
    let x0 = 0, y0 = 0, dx = 0, state: "no" | "maybe" | "dragging" = "no", id = -1;

    row.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      x0 = e.clientX; y0 = e.clientY; dx = 0; state = "maybe"; id = e.pointerId;
    });
    row.addEventListener("pointermove", (e) => {
      if (e.pointerId !== id || state === "no") return;
      const ddx = e.clientX - x0, ddy = e.clientY - y0;
      if (state === "maybe") {
        const scrolling = Math.abs(ddy) > 8 && Math.abs(ddy) > Math.abs(ddx);
        const swiping = ddx < -8 && Math.abs(ddx) > Math.abs(ddy);
        if (scrolling) { state = "no"; return; }
        if (!swiping) return;
        state = "dragging";
        row.classList.add("dragging");
        row.setPointerCapture(e.pointerId);
      }
      dx = Math.min(0, ddx);
      front.style.transform = `translateX(${dx}px)`;
    });
    const end = (e: PointerEvent) => {
      if (e.pointerId !== id) return;
      const dragged = state === "dragging";
      state = "no";
      row.classList.remove("dragging");
      if (!dragged) return;
      if (-dx > row.offsetWidth * THRESHOLD) void hide(row);
      else front.style.transform = "";
    };
    row.addEventListener("pointerup", end);
    row.addEventListener("pointercancel", end);
    // A swipe should not also open the title.
    front.addEventListener("click", (e) => {
      if (dx < -8) { e.preventDefault(); dx = 0; }
    });
  });

  // VoiceOver: the hidden button in each row.
  list.addEventListener("click", (e) => {
    const b = (e.target as Element).closest<HTMLElement>("[data-hide]");
    const row = b?.closest<HTMLElement>("[data-row]");
    if (row) void hide(row);
  });
}

// ── Start ────────────────────────────────────────────────────────────────────

function initOnce(selector: string, init: (el: HTMLElement) => void): void {
  const el = document.querySelector<HTMLElement>(selector);
  if (!el || el.dataset.init) return;
  el.dataset.init = "1";
  init(el);
}

document.addEventListener("astro:page-load", () => {
  initOnce("[data-just-watched]", initJustWatched);
  initOnce("[data-continue]", initSwipe);
});
