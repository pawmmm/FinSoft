// Exact money arithmetic for figures the page works out itself (simulated entries): whole cents as BigInt, never
// floating point. Amounts cross the API as decimal strings; these turn them into cents and back.

const AMOUNT = /^-?\d+(\.\d{0,2})?$/;

/** "1,234.5" or "$1234.50" → 123450n; null when it is not an amount (more than two decimals is not one) */
export function toCents(text: string | null | undefined): bigint | null {
  const clean = (text ?? "").replace(/[$,\s]/g, "");
  if (!AMOUNT.test(clean)) return null;
  const negative = clean.startsWith("-");
  const [whole, fraction = ""] = clean.replace("-", "").split(".");
  const cents = BigInt(whole) * 100n + BigInt((fraction + "00").slice(0, 2));
  return negative ? -cents : cents;
}

/** 123450n → "1234.50" */
export function fromCents(cents: bigint): string {
  const negative = cents < 0n;
  const abs = negative ? -cents : cents;
  const text = `${abs / 100n}.${(abs % 100n).toString().padStart(2, "0")}`;
  return negative && abs !== 0n ? `-${text}` : text;
}

/** a / b rounded half away from zero */
function divide(a: bigint, b: bigint): bigint {
  const negative = a < 0n !== b < 0n;
  const [x, y] = [a < 0n ? -a : a, b < 0n ? -b : b];
  const q = (2n * x + y) / (2n * y);
  return negative ? -q : q;
}

/** cents × a decimal factor (e.g. the period's months, "11.129032258065"), to the cent */
export function times(cents: bigint, factor: string): bigint {
  const [whole, fraction = ""] = factor.replace("-", "").split(".");
  const scale = 10n ** BigInt(fraction.length);
  const value = (BigInt(whole) * scale + BigInt(fraction || "0")) * (factor.startsWith("-") ? -1n : 1n);
  return divide(cents * value, scale);
}

/** A part's share of a total as "12.34" (percent), or null when either is not positive */
export function share(part: bigint, total: bigint): string | null {
  if (part <= 0n || total <= 0n) return null;
  const hundredths = divide(part * 10000n, total);
  return `${hundredths / 100n}.${(hundredths % 100n).toString().padStart(2, "0")}`;
}
