// Shows the app when the session allows it, else the sign-in screen. A 401 from any request (session
// ended elsewhere, password changed) re-checks the session.
import { useEffect, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { SESSION_KEY, SIGNED_OUT, useSession } from "./session";
import { SignIn } from "./SignIn";

export function Gate({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const session = useSession();
  useEffect(() => {
    const recheck = () => client.invalidateQueries({ queryKey: SESSION_KEY });
    window.addEventListener(SIGNED_OUT, recheck);
    return () => window.removeEventListener(SIGNED_OUT, recheck);
  }, [client]);
  if (session.isPending) return <div className="state">Loading…</div>;
  if (session.isError)
    return (
      <div className="state" role="alert">
        <h2>FinSoft is unavailable</h2>
        <p>{(session.error as Error).message}</p>
      </div>
    );
  if (session.data.auth === "password" && !session.data.user) return <SignIn />;
  return <>{children}</>;
}
