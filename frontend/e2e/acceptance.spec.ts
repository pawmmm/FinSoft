import { test, expect } from "@playwright/test";
import { date, decimal, money } from "../src/api";

test("decimal formatting retains exact rounding and tiny residues", () => {
  expect(money("12345678901234567890.125")).toBe(
    "$12,345,678,901,234,567,890.13",
  );
  expect(money("-1.005")).toBe("−$1.01");
  expect(decimal("1.234567890123456789", 12)).toBe("1.234567890123");
  expect(decimal("-0.000000000000000001", 12)).toBe("−<0.000000000001");
  expect(decimal("1.23E+4", 4)).toBe("12,300");
  expect(decimal("1E-4", 8)).toBe("0.0001");
  expect(money(null)).toBe("Unknown");
  expect(money("0")).toBe("$0.00");
  expect(date("2026-01-01")).toBe("Jan 1, 2026");
});
