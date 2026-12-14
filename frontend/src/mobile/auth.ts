// Scrob Mobile – login, first start and the session cookie, on the server (SSR).
// Calls the backend directly, like api.ts; used by /m/login and /m/welcome.

const BACKEND_PORT = (import.meta.env.BACKEND_PORT as string | undefined) ?? "7331";
const BASE = `http://localhost:${BACKEND_PORT}`;
const WEEK = 60 * 60 * 24 * 7;

export type LoginResult = { token: string; expiresIn: number } | { twoFactor: string } | { error: number; detail: string };

interface CookieJar {
  set(name: string, value: string, options: Record<string, unknown>): void;
}

async function detail(res: Response): Promise<string> {
  const data = await res.json().catch(() => ({}));
  return typeof data.detail === "string" ? data.detail : "";
}

/** False only when the backend says there is no user yet (first start). */
export async function hasUsers(): Promise<boolean> {
  try {
    const res = await fetch(`${BASE}/auth/has-users`);
    return res.ok ? Boolean((await res.json()).has_users) : true;
  } catch {
    return true;
  }
}

export async function login(username: string, password: string): Promise<LoginResult> {
  const body = new URLSearchParams({ username, password, remember: "true" });
  const res = await fetch(`${BASE}/auth/login`, { method: "POST", body });
  if (!res.ok) return { error: res.status, detail: await detail(res) };
  const data = await res.json();
  if (data.requires_2fa && data.temp_token) return { twoFactor: data.temp_token };
  return { token: data.access_token, expiresIn: data.expires_in ?? WEEK };
}

export async function verifyTwoFactor(tempToken: string, code: string): Promise<LoginResult> {
  const res = await fetch(`${BASE}/auth/2fa/verify-login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ temp_token: tempToken, code }),
  });
  if (!res.ok) return { error: res.status, detail: await detail(res) };
  const data = await res.json();
  return { token: data.access_token, expiresIn: data.expires_in ?? WEEK };
}

/** Creates the first account (it becomes admin). Returns an error text, or null. */
export async function register(username: string, email: string, password: string): Promise<{ error: number; detail: string } | null> {
  const res = await fetch(`${BASE}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, email, password }),
  });
  return res.ok ? null : { error: res.status, detail: await detail(res) };
}

/** Whether the browser reached us over HTTPS (also behind a proxy), so the cookie may be Secure. */
export function isSecure(url: URL, request: Request): boolean {
  const forwarded = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim().toLowerCase();
  return forwarded ? forwarded === "https" : url.protocol === "https:";
}

export function setSession(cookies: CookieJar, token: string, expiresIn: number, secure: boolean): void {
  cookies.set("token", token, { path: "/", httpOnly: true, sameSite: "lax", secure, maxAge: expiresIn });
}

/** Only a path on this site is a safe place to go after logging in. */
export function safeNext(next: string | null | undefined): string {
  return next && next.startsWith("/m") && !next.startsWith("//") ? next : "/m";
}

export interface SessionUser {
  id: number;
  username: string;
  display_name?: string | null;
  email?: string | null;
  is_admin?: boolean;
}

/** The signed-in user. Throws AuthRejected when the token isn't valid any more. */
export class AuthRejected extends Error {}

export async function me(token: string): Promise<SessionUser> {
  const res = await fetch(`${BASE}/auth/me`, { headers: { Authorization: `Bearer ${token}` } });
  if (res.status === 401) throw new AuthRejected("token rejected");
  if (!res.ok) throw new Error(`/auth/me answered ${res.status}`);
  return res.json();
}

/** A fresh token with a new expiry (sliding session), or null. */
export async function renewSession(token: string): Promise<{ token: string; expiresIn: number } | null> {
  const res = await fetch(`${BASE}/auth/session/renew`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) return null;
  const data = await res.json();
  return data.access_token && data.expires_in ? { token: data.access_token, expiresIn: data.expires_in } : null;
}
