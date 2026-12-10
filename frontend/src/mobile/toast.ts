// Scrob Mobile – message at the bottom with Undo (principle 6: everything can be undone).
// One message at a time; a new one replaces the old.
import { t as tr } from "./i18n";

let el: HTMLDivElement | null = null;
let timer: number | undefined;

function create(): HTMLDivElement {
  if (el && document.body.contains(el)) return el;
  el = document.createElement("div");
  el.className = "toast";
  el.setAttribute("role", "status");
  el.setAttribute("aria-live", "polite");
  el.innerHTML = '<span class="toast-text"></span><button type="button" class="toast-button"></button>';
  document.body.append(el);
  return el;
}

export function showToast(text: string, undo?: () => void | Promise<void>, ms = 5000): void {
  const t = create();
  t.querySelector(".toast-text")!.textContent = text;
  const button = t.querySelector<HTMLButtonElement>(".toast-button")!;
  button.hidden = !undo;
  button.textContent = tr("common.undo");
  button.onclick = undo
    ? async () => {
        hideToast();
        await undo();
      }
    : null;
  t.classList.add("shown");
  clearTimeout(timer);
  timer = window.setTimeout(hideToast, ms);
}

export function hideToast(): void {
  el?.classList.remove("shown");
}

document.addEventListener("astro:before-swap", hideToast);
