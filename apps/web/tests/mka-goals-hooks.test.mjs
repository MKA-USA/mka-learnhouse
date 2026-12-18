import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";

const left = readFileSync(new URL("../components/Dashboard/Menus/DashLeftMenu.tsx", import.meta.url), "utf8");
const mobile = readFileSync(new URL("../components/Dashboard/Menus/DashMobileMenu.tsx", import.meta.url), "utf8");

describe("department goals nav hooks (MKA fork)", () => {
  test("DashLeftMenu links to /dash/goals right after Compliance, same scope gate", () => {
    const i = left.indexOf('href="/dash/compliance"');
    const j = left.indexOf('href="/dash/goals"');
    expect(i).toBeGreaterThan(-1);
    expect(j).toBeGreaterThan(i);
    expect(left.slice(i, j)).not.toContain("canSeeUsers");
    const line = left.slice(0, j).split("\n").slice(-3).join("\n");
    expect(line).toContain("mkaScope !== 'none'");
    expect(left).toContain('label="Department goals"');
    expect(left).toContain("{/* MKA fork */}");
  });
  test("DashMobileMenu has the Department goals entry after Compliance, gated and marked", () => {
    const m = mobile.split("\n").find((l) => l.includes("/dash/goals"));
    expect(m).toBeDefined();
    expect(m).toContain("mkaScope !== 'none'");
    expect(m).toContain("Department goals");
    expect(m).toContain("// MKA fork");
    expect(mobile.indexOf("/dash/goals")).toBeGreaterThan(mobile.indexOf("/dash/compliance"));
  });
});
