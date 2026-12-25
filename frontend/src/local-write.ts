// Writes carry the session's token (refreshed once if stale); the server also checks they come from
// this app's own origin.
import { ApiError, get } from "./api";
import { SIGNED_OUT, type Session } from "./session/session";

let token: string | null = null;

export async function localWrite<T>(
  url: string,
  body: unknown,
  method: "POST" | "PUT" | "DELETE" = "POST",
): Promise<T> {
  for (let attempt = 0; attempt < 2; attempt++) {
    token ??= (await get<Session>("/session")).token;
    const response = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json", "X-Finsoft-Token": token ?? "" },
      body: method === "DELETE" ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    if (response.status === 401) {
      token = null;
      window.dispatchEvent(new Event(SIGNED_OUT));
      throw new ApiError(401, "Your session ended. Sign in again.");
    }
    if (response.status === 403 && attempt === 0) {
      token = null;
      continue;
    }
    const result = await response.json();
    if (!response.ok)
      throw new ApiError(
        response.status,
        typeof result.detail === "string"
          ? result.detail
          : "Check the fields and retry.",
      );
    return result;
  }
  throw new Error("Reload the app to refresh the session token.");
}

export function forgetToken() {
  token = null;
}
