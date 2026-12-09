// Scrob Mobile – open classic Scrob (see src/mobile/startPage.ts).
import type { APIRoute } from "astro";
import { CLASSIC_COOKIE } from "../../mobile/startPage";

export const GET: APIRoute = ({ cookies, redirect }) => {
  cookies.set(CLASSIC_COOKIE, "1", { path: "/", sameSite: "lax", httpOnly: true, maxAge: 60 * 60 * 24 * 30 });
  return redirect("/", 302);
};
