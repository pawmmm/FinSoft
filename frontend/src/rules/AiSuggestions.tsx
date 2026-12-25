// AI suggestions (docs/payees.md): when rules, aliases and the books' history cannot tell a bank transaction's payee or
// category, OpenAI suggests both; the question shows the suggestion and your answer decides. The key is kept in the
// secret store and never shown again; this shows the month's spend against its cap and how often you kept a suggestion.
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { get, money } from "../api";
import { localWrite } from "../local-write";
import { EditText } from "../edit/EditText";
import { Loading, Problem, Section } from "../ui/Layout";

type AiStatus = {
  key_set: boolean;
  enabled: boolean;
  model: string;
  monthly_cap_usd: string;
  price_input_per_mtok: string;
  price_output_per_mtok: string;
  paused: { at: string; problem: string } | null;
  spent_this_month_usd: string;
  calls_this_month: number;
  transactions_this_month: number;
  last_problem: { at: string; outcome: string } | null;
  acceptance: { payees_suggested: number; payees_kept: number; categories_suggested: number; categories_kept: number };
};

const rate = (kept: number, of: number) => (of ? `${kept} of ${of} (${Math.round((100 * kept) / of)}%)` : "none yet");

export function AiSuggestions() {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ["ai"], queryFn: () => get<AiStatus>("/ai") });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function act(run: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await run();
      await client.invalidateQueries({ queryKey: ["ai"] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (q.isPending) return <Loading />;
  if (q.isError) return <Problem message={q.error.message} />;
  const s = q.data;
  return (
    <Section
      title="AI suggestions"
      label="AI suggestions"
      meta="When no rule, payee or past filing decides a bank transaction, OpenAI suggests its payee and category. The question shows the suggestion; your answer decides. Sent: the bank's wording, amount, date, Plaid's merchant and category, your category list and likely payees — never names or account numbers."
    >
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      {s.key_set ? (
        <>
          <p className="rule-line">
            <label className="field-inline">
              <input
                type="checkbox"
                checked={s.enabled}
                disabled={busy}
                onChange={(e) => void act(() => localWrite("/api/v1/ai/settings", { enabled: e.target.checked }, "PUT"))}
              />{" "}
              Suggest payees and categories
            </label>
          </p>
          <p className="rule-line">
            Model{" "}
            <EditText value={s.model} label="Model" maxLength={60} onSave={(model) => localWrite("/api/v1/ai/settings", { model }, "PUT")} />
            ; at most{" "}
            <EditText
              value={money(s.monthly_cap_usd)}
              label="Monthly cap"
              maxLength={10}
              onSave={(cap) => localWrite("/api/v1/ai/settings", { monthly_cap_usd: cap.replace(/[$,\s]/g, "") }, "PUT")}
            />{" "}
            a month. This month: {money(s.spent_this_month_usd, 4)} for {s.transactions_this_month} transaction
            {s.transactions_this_month === 1 ? "" : "s"} in {s.calls_this_month} call{s.calls_this_month === 1 ? "" : "s"}.
          </p>
          <p className="rule-line">
            The model's price per million tokens:{" "}
            <EditText
              value={money(s.price_input_per_mtok, 4)}
              label="Input price per million tokens"
              maxLength={12}
              onSave={(p) => localWrite("/api/v1/ai/settings", { price_input_per_mtok: p.replace(/[$,\s]/g, "") }, "PUT")}
            />{" "}
            in,{" "}
            <EditText
              value={money(s.price_output_per_mtok, 4)}
              label="Output price per million tokens"
              maxLength={12}
              onSave={(p) => localWrite("/api/v1/ai/settings", { price_output_per_mtok: p.replace(/[$,\s]/g, "") }, "PUT")}
            />{" "}
            out. Change them with the model (OpenAI's pricing page), so the spend and the cap stay right.
          </p>
          {s.paused && (
            <p className="edit-error" role="alert">
              Paused since {new Date(s.paused.at).toLocaleString()}: {s.paused.problem}. Change the model or the key, or turn
              suggestions off and on, to try again.
            </p>
          )}
          <p className="rule-line">
            Kept: payees {rate(s.acceptance.payees_kept, s.acceptance.payees_suggested)}; categories{" "}
            {rate(s.acceptance.categories_kept, s.acceptance.categories_suggested)}.
          </p>
          {s.last_problem && (
            <p className="form-help">
              Last problem: {s.last_problem.outcome} ({new Date(s.last_problem.at).toLocaleString()})
            </p>
          )}
          <p className="rule-line">
            <button
              type="button"
              className="link-button"
              disabled={busy}
              onClick={() => void act(() => localWrite("/api/v1/ai/key", {}, "DELETE"))}
            >
              Remove the OpenAI key
            </button>
          </p>
        </>
      ) : (
        <OpenAiKeyForm onDone={() => void act(async () => {})} />
      )}
    </Section>
  );
}

export function OpenAiKeyForm({ onDone }: { onDone: () => void }) {
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="bank-keys"
      aria-label="OpenAI key"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          await localWrite("/api/v1/ai/key", { key: key.trim() }, "PUT");
          setKey("");
          onDone();
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label>
        OpenAI API key
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" required maxLength={320} />
      </label>
      <button type="submit" className="primary-button" disabled={busy}>
        {busy ? "Saving…" : "Save key"}
      </button>
      {error && (
        <p className="edit-error" role="alert">
          {error}
        </p>
      )}
      <p className="form-help">From platform.openai.com → API keys. Kept in the secret store; never shown again.</p>
    </form>
  );
}
