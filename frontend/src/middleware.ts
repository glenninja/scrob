// The cookie gate in front of every page and the backend proxy.
// Logged in: the token is checked against the backend and renewed on page loads
// (sliding session). Logged out: everything but the login pages, the webhooks
// and static files leads to /m/login. Where a page leads is decided in
// mobile/startPage.ts.
import { defineMiddleware } from "astro:middleware";
import { AuthRejected, isSecure, me, renewSession, setSession } from "./mobile/auth";
import { loginAddress, mobileStart } from "./mobile/startPage";

const PUBLIC_ROUTES = ["/m/login", "/m/welcome", "/logout", "/sw.js", "/offline.html"];
// Radarr, Sonarr and Jellyfin call these with an API key of their own; the
// backend checks it. /auth/has-users is asked before anyone has logged in.
const PUBLIC_PREFIXES = [
  "/api/proxy/webhooks/",
  "/api/proxy/auth/has-users",
  "/api/proxy/radarr-compat/",
  "/api/proxy/sonarr-compat/",
];

const SECURITY_HEADERS: Record<string, string> = {
  "X-Frame-Options": "DENY",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
};

export const onRequest = defineMiddleware(async (context, next) => {
  const token = context.cookies.get("token")?.value;
  const { pathname } = context.url;

  // A request to the proxy carrying a Scrob API key is judged by the backend.
  const hasApiKey =
    pathname.startsWith("/api/proxy/") &&
    (context.request.headers.get("X-Api-Key") !== null || context.url.searchParams.has("api_key"));
  const isStaticAsset = /\.(js|css|woff2?|ico|png|svg|webp|jpg|jpeg|webmanifest|json|xml)$/.test(pathname);
  const isPublic =
    hasApiKey || isStaticAsset || PUBLIC_ROUTES.includes(pathname) || PUBLIC_PREFIXES.some((p) => pathname.startsWith(p));

  if (token) {
    try {
      context.locals.user = await me(token);
      context.locals.token = token;
      const isPageLoad =
        context.request.method === "GET" &&
        !isStaticAsset &&
        !pathname.startsWith("/api/") &&
        (context.request.headers.get("accept") ?? "").includes("text/html");
      if (isPageLoad) {
        // Best effort: keep the current token if renewing fails.
        const renewed = await renewSession(token).catch(() => null);
        if (renewed) {
          setSession(context.cookies, renewed.token, renewed.expiresIn, isSecure(context.url, context.request));
          context.locals.token = renewed.token;
        }
      }
    } catch (e) {
      // Only a rejected token ends the session; a backend restart or a network
      // blip just makes this one request anonymous.
      if (e instanceof AuthRejected) context.cookies.delete("token", { path: "/" });
      if (!isPublic) return context.redirect(loginAddress(pathname, context.url.search), 302);
    }
  } else if (!isPublic) {
    return context.redirect(loginAddress(pathname, context.url.search), 302);
  }

  const start = mobileStart(context.url, context.cookies, !!context.locals.user);
  if (start) return context.redirect(start.location, start.status);

  const response = await next();
  for (const [header, value] of Object.entries(SECURITY_HEADERS)) {
    response.headers.set(header, value);
  }
  if (response.headers.get("content-type")?.includes("text/html")) {
    const vary = new Set((response.headers.get("vary") ?? "").split(",").map((v) => v.trim()).filter(Boolean));
    vary.add("Cookie");
    response.headers.set("Vary", [...vary].join(", "));
  }
  return response;
});
