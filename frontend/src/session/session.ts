// The browser's session with the server: whether sign-in is needed, who is signed in, and the token
// writes carry. With no users the server serves only this computer and gives a per-process token.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, get } from "../api";

export type Session = {
  auth: "none" | "password";
  user: { name: string; role: string } | null;
  token: string | null;
};

export const SESSION_KEY = ["session"];
export const SIGNED_OUT = "finsoft:signed-out";

export function useSession() {
  return useQuery({
    queryKey: SESSION_KEY,
    queryFn: () => get<Session>("/session"),
    staleTime: Infinity,
    retry: 0,
  });
}

async function send(method: "POST" | "DELETE", body?: unknown): Promise<Session> {
  const response = await fetch("/api/v1/session", {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new ApiError(
      response.status,
      typeof result.detail === "string" ? result.detail : "Sign-in failed. Retry.",
    );
  return result;
}

export function useSessionActions() {
  const client = useQueryClient();
  return {
    async signIn(name: string, password: string) {
      const session = await send("POST", { name, password });
      client.removeQueries({ predicate: (q) => q.queryKey[0] !== SESSION_KEY[0] });
      client.setQueryData(SESSION_KEY, session);
    },
    async signOut() {
      const session = await send("DELETE");
      client.removeQueries({ predicate: (q) => q.queryKey[0] !== SESSION_KEY[0] });
      client.setQueryData(SESSION_KEY, session);
    },
  };
}
