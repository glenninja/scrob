// Scrob Mobil – öppna gamla Scrob (se src/mobil/startsida.ts).
import type { APIRoute } from "astro";
import { KLASSISK_COOKIE } from "../../mobil/startsida";

export const GET: APIRoute = ({ cookies, redirect }) => {
  cookies.set(KLASSISK_COOKIE, "1", { path: "/", sameSite: "lax", httpOnly: true, maxAge: 60 * 60 * 24 * 30 });
  return redirect("/", 302);
};
