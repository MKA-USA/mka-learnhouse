import { afterEach, describe, expect, test } from "bun:test";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { LhClient, SafetyError, TARGETS } from "@mka/compliance-core";
import { parseArgs } from "../src/args";
import { MAX_REJECTS_SHOWN, cmdMembersImport, formatReport, importQuery } from "../src/commands-members";
import { initTarget } from "../src/target";

const PROD = TARGETS.prod.host;
const csv = () => { const f = join(mkdtempSync(join(tmpdir(), "mi-")), "m.csv"); writeFileSync(f, "a,b\n1,2\n"); return f; };
const mock = (report: unknown = { dry_run: true, total_rows: 1 }) => {
  const seen: { method: string; path: string; query: URLSearchParams; form: FormData | null }[] = [];
  const fetchFn = (async (url: string, init: RequestInit) => {
    const u = new URL(url); seen.push({ method: String(init.method), path: u.pathname, query: u.searchParams, form: init.body instanceof FormData ? init.body : null });
    return new Response(JSON.stringify(report), { status: 200, headers: { "content-type": "application/json" } });
  }) as unknown as typeof fetch;
  return { seen, client: new LhClient({ baseUrl: "https://x.test/api/v1", token: "t", orgSlug: "mka", delayMs: 0, maxRetries: 0, fetch: fetchFn }) };
};
const quiet = async <T>(fn: () => Promise<T>) => { const l = console.log; console.log = () => {}; try { return await fn(); } finally { console.log = l; } };

describe("members-import", () => {
  afterEach(() => { initTarget(parseArgs([]), {}); });
  test("without --apply it sends apply=false and uploads the file", async () => {
    initTarget(parseArgs(["members-import"]), {});
    const { seen, client } = mock();
    await quiet(() => cmdMembersImport(parseArgs(["members-import", csv()]), client));
    expect(seen).toHaveLength(1);
    expect(seen[0]!.path).toBe("/api/v1/mka/members/import");
    expect(seen[0]!.query.get("apply")).toBe("false"); expect(seen[0]!.query.get("partial")).toBe("false"); expect(seen[0]!.query.get("org_slug")).toBe("mka");
    expect((seen[0]!.form!.get("file") as File).name).toBe("m.csv");
  });
  test("--apply needs the write gate, --partial is forwarded", async () => {
    initTarget(parseArgs(["members-import"]), {});
    const { seen, client } = mock({ dry_run: false });
    await expect(cmdMembersImport(parseArgs(["members-import", csv(), "--apply"]), client)).rejects.toBeInstanceOf(SafetyError);
    expect(seen).toHaveLength(0);
    await quiet(() => cmdMembersImport(parseArgs(["members-import", csv(), "--apply", "--partial", "--confirm-staging"]), client));
    expect(seen[0]!.query.get("apply")).toBe("true"); expect(seen[0]!.query.get("partial")).toBe("true");
  });
  test("a value on --apply or --partial is refused, never read as on (--apply=false must not write)", async () => {
    initTarget(parseArgs(["members-import"]), {});
    const { seen, client } = mock({ dry_run: false });
    for (const bad of [["--apply=false"], ["--apply=0"], ["--partial=false"]]) {
      await expect(cmdMembersImport(parseArgs(["members-import", csv(), ...bad, "--confirm-staging"]), client)).rejects.toThrow(/takes no value/);
    }
    expect(seen).toHaveLength(0);
    expect(() => importQuery(parseArgs(["x", "--apply=false"]), "s")).toThrow(/takes no value/);
  });
  test("a prod target without --confirm-prod is refused before any request", () => {
    expect(() => initTarget(parseArgs(["members-import", "f.csv", "--target", "prod"]), {})).toThrow(SafetyError);
    expect(() => initTarget(parseArgs(["members-import", "f.csv", "--target", "prod", "--confirm-staging"]), {})).toThrow(SafetyError);
  });
  test("prod --apply needs --write on top of --confirm-prod", async () => {
    initTarget(parseArgs(["members-import", "--target", "prod", "--confirm-prod", PROD]), { LH_API_TOKEN: "x", LH_TOKEN_TARGET: "prod" });
    const { seen, client } = mock();
    await expect(cmdMembersImport(parseArgs(["members-import", csv(), "--apply", "--confirm-prod", PROD]), client)).rejects.toBeInstanceOf(SafetyError);
    expect(seen).toHaveLength(0);
  });
  test("usage and missing file errors", async () => {
    await expect(cmdMembersImport(parseArgs(["members-import"]))).rejects.toThrow("usage");
    await expect(cmdMembersImport(parseArgs(["members-import", "/nonexistent/x.csv"]))).rejects.toThrow("file not found");
  });
  test("importQuery", () => { expect(importQuery(parseArgs(["x"]), "s")).toEqual({ org_slug: "s", apply: "false", partial: "false" }); });
});

describe("formatReport", () => {
  test("prints counts and only the first N reject reasons, never ids or emails", () => {
    const rejects = Array.from({ length: 25 }, (_, i) => ({ line: i + 2, contact_id: `003SECRET${i}`, reason: "unknown_majlis" }));
    const out = formatReport({ dry_run: true, total_rows: 30, created: 5, rejects, by_majlis: { Chicago: 3 }, by_region: { Midwest: 3 }, automatch: { linked: 2, pending: 1 } });
    expect(out).toContain("DRY RUN"); expect(out).toContain("created"); expect(out).toContain("first 10 of 25"); expect(out).toContain("Chicago");
    expect(out).toContain("automatch linked");
    expect(out.match(/line \d+:/g)!.length).toBe(MAX_REJECTS_SHOWN);
    expect(out).not.toContain("003SECRET"); expect(out).not.toContain("@");
  });
  test("tolerates an empty report", () => { expect(formatReport({})).toContain("rejects"); });
});
