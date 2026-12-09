// Scrob Mobile: the four tabs and which one is active for a path.
// Fork-owned file (branch mobil in glenninja/scrob).

export type TabId = "home" | "explore" | "shelf" | "history";

export interface Tab {
  id: TabId;
  name: string;
  href: string;
}

export const MOBILE_BASE = "/m";

export const TABS: readonly Tab[] = [
  { id: "home", name: "Hem", href: MOBILE_BASE },
  { id: "explore", name: "Utforska", href: `${MOBILE_BASE}/explore` },
  { id: "shelf", name: "Hyllan", href: `${MOBILE_BASE}/shelf` },
  { id: "history", name: "Historik", href: `${MOBILE_BASE}/history` },
];

/** The tab to highlight for a path, or null (e.g. Settings). */
export function activeTab(pathname: string): TabId | null {
  const p = pathname.replace(/\/+$/, "") || "/";
  if (p === MOBILE_BASE) return "home";
  for (const t of TABS) {
    if (t.id !== "home" && (p === t.href || p.startsWith(`${t.href}/`))) return t.id;
  }
  return null;
}
