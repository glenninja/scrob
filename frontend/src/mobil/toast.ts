// Scrob Mobil – meddelande längst ner med Ångra (princip 6: allt går att ångra).
// Ett meddelande i taget; ett nytt ersätter det gamla.

let el: HTMLDivElement | null = null;
let timer: number | undefined;

function skapa(): HTMLDivElement {
  if (el && document.body.contains(el)) return el;
  el = document.createElement("div");
  el.className = "toast";
  el.setAttribute("role", "status");
  el.setAttribute("aria-live", "polite");
  el.innerHTML = '<span class="toast-text"></span><button type="button" class="toast-knapp"></button>';
  document.body.append(el);
  return el;
}

export function visaToast(text: string, angra?: () => void | Promise<void>, ms = 5000): void {
  const t = skapa();
  t.querySelector(".toast-text")!.textContent = text;
  const knapp = t.querySelector<HTMLButtonElement>(".toast-knapp")!;
  knapp.hidden = !angra;
  knapp.textContent = "Ångra";
  knapp.onclick = angra
    ? async () => {
        dolj();
        await angra();
      }
    : null;
  t.classList.add("visas");
  clearTimeout(timer);
  timer = window.setTimeout(dolj, ms);
}

export function dolj(): void {
  el?.classList.remove("visas");
}

document.addEventListener("astro:before-swap", dolj);
