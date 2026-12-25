// The sign-in screen, shown instead of the app while this installation needs a session.
import { useState } from "react";
import { useSessionActions } from "./session";

export function SignIn() {
  const { signIn } = useSessionActions();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  return (
    <main className="signin-page">
      <form
        className="signin-card"
        aria-label="Sign in"
        onSubmit={async (event) => {
          event.preventDefault();
          setBusy(true);
          setError("");
          try {
            await signIn(name.trim(), password);
          } catch (e) {
            setError((e as Error).message);
            setPassword("");
          } finally {
            setBusy(false);
          }
        }}
      >
        <span className="signin-name">FinSoft</span>
        <h1>Sign in</h1>
        <label>
          Name
          <input
            name="username"
            autoComplete="username"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            autoFocus
          />
        </label>
        <label>
          Password
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        {error && (
          <p className="edit-error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" disabled={busy || !name.trim() || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
