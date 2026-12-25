// Shows first-time set-up instead of the app while the installation has no books. Any other answer (set up already, or a
// server without this route) shows the app, which reports its own problems.
import { useEffect, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate, useLocation } from "react-router";
import { ApiError, get } from "../api";
import { SESSION_KEY } from "../session/session";
import { SetupPage, type AccountKind } from "./SetupPage";

type Status = { needed: boolean; account_kinds: AccountKind[] };

export function SetupGate({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const { pathname } = useLocation();
  const [finished, setFinished] = useState(false);
  const [first, setFirst] = useState<string | null>(null); // the page to open once set-up is over
  useEffect(() => {
    if (first && pathname === first) setFinished(true); // there first, or the app's own start page would win
  }, [first, pathname]);
  const status = useQuery({
    queryKey: ["setup"],
    queryFn: () => get<Status>("/setup"),
    staleTime: Infinity,
    gcTime: Infinity,
    retry: (n, error) => !(error instanceof ApiError) && n < 1,
  });
  if (status.isPending) return <div className="state">Loading…</div>;
  if (finished || !status.data?.needed) return <>{children}</>;
  if (first) return <Navigate to={first} replace />;
  return (
    <SetupPage
      kinds={status.data.account_kinds}
      onFinish={(path) => {
        client.removeQueries({ predicate: (q) => q.queryKey[0] !== SESSION_KEY[0] && q.queryKey[0] !== "setup" });
        setFirst(path);
      }}
    />
  );
}
