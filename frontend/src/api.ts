export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
export async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v1${path}`, { cache: "no-store" });
  if (response.status === 401 && path !== "/session")
    window.dispatchEvent(new Event("finsoft:signed-out"));
  if (!response.ok) {
    let message = "The local application could not complete this request.";
    try {
      message = (await response.json()).detail ?? message;
    } catch {
      /* non-JSON failure */
    }
    throw new ApiError(response.status, message);
  }
  return response.json();
}

// Format decimal strings directly: no binary-number conversion of financial facts.
export function decimal(
  value: string | null | undefined,
  places = 8,
  fixed = false,
  residue = true,
): string {
  if (value == null || value === "") return "Unknown";
  const match = /^(-?)(\d+)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/.exec(value);
  if (!match) return value;
  let [, sign, whole, fraction = "", exponent = "0"] = match;
  const digits = whole + fraction;
  const point = whole.length + Number(exponent);
  if (point <= 0) {
    whole = "0";
    fraction = "0".repeat(-point) + digits;
  } else if (point >= digits.length) {
    whole = digits + "0".repeat(point - digits.length);
    fraction = "";
  } else {
    whole = digits.slice(0, point);
    fraction = digits.slice(point);
  }
  whole = whole.replace(/^0+(?=\d)/, "");
  const keep = fraction.slice(0, places).padEnd(places, "0");
  let scaled = BigInt(whole + keep);
  if (fraction.length > places && fraction[places] >= "5") scaled += 1n;
  const rounded = scaled.toString().padStart(places + 1, "0");
  whole = places ? rounded.slice(0, -places) : rounded;
  fraction = places ? rounded.slice(-places) : "";
  if (!fixed) fraction = fraction.replace(/0+$/, "");
  const negative = sign && scaled !== 0n ? "−" : "";
  // Keep tiny nonzero residues visible rather than presenting a false zero.
  if (residue && scaled === 0n && /[1-9]/.test(digits))
    return `${sign ? "−" : ""}<${places ? `0.${"0".repeat(places - 1)}1` : "1"}`;
  return (
    negative +
    whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") +
    (fraction ? "." + fraction : "")
  );
}
export function money(value: string | null | undefined, places = 2): string {
  if (value == null) return "Unknown";
  const formatted = decimal(value, places, true, false); // money rounds: $0, never "$<1"
  return formatted.startsWith("−")
    ? `−$${formatted.slice(1)}`
    : `$${formatted}`;
}
/** A moment (ISO timestamp) in the viewer's time zone: "Nov 19, 2026, 3:06 AM". */
export function dateTime(value: string | null | undefined): string {
  if (!value) return "Unknown time";
  const at = new Date(value);
  if (Number.isNaN(at.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(at);
}

export function date(value: string | null | undefined): string {
  if (!value) return "Unknown date";
  const [y, m, d] = value.slice(0, 10).split("-").map(Number);
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(y, m - 1, d)));
}
