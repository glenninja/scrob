/// <reference path="../.astro/types.d.ts" />
/// <reference types="astro/client" />

declare namespace App {
  interface Locals {
    user: import("./mobile/auth").SessionUser | null;
    token: string | undefined;
  }
}
