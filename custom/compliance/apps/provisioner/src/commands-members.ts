import { existsSync, readFileSync, statSync } from "node:fs";
import { basename } from "node:path";
import { LhClient, LhHttpError, SafetyError } from "@mka/compliance-core";
import type { Args } from "./args";
import { confirmHint, currentTarget, orgSlug, writeOk } from "./target";

/** Mirrors MAX_IMPORT_BYTES in apps/api/src/routers/mka_members.py. */
export const MAX_MEMBER_IMPORT_BYTES = 10 * 1024 * 1024;
/** How many reject reasons the table shows (never the CSV rows, names or emails). */
export const MAX_REJECTS_SHOWN = 10;

/** Subset of ImportReport (apps/api/src/services/mka/members_import.py) the CLI prints. Every field is optional: print what came back. */
export interface MemberImportReport {
  dry_run?: boolean; partial?: boolean; import_id?: number | null; total_rows?: number; created?: number; updated?: number; unchanged?: number;
  deactivated?: number; purged?: number; skipped_non_khadim?: number; profile_updates?: number; profile_update_failures?: number;
  by_region?: Record<string, number>; by_majlis?: Record<string, number>; rejects?: { line?: number; contact_id?: string | null; reason?: string }[];
  automatch?: Record<string, unknown> | null;
}

/** A boolean flag is bare (`--apply`). `--apply=false` / `--apply false` must never read as "on", so any value is refused. */
export function boolFlag(a: Args, name: string): boolean {
  const v = a.flag(name);
  if (v === undefined) return false;
  if (v === true) return true;
  throw new Error(`--${name} takes no value (got "${v}"): pass it bare to turn it on, or leave it out`);
}

/** Query sent to POST /mka/members/import. `apply` is always sent explicitly, `false` unless --apply. */
export function importQuery(a: Args, slug: string): Record<string, string> {
  return { org_slug: slug, apply: boolFlag(a, "apply") ? "true" : "false", partial: boolFlag(a, "partial") ? "true" : "false" };
}

const table = (rows: [string, string | number][]) => {
  const w = Math.max(...rows.map(([k]) => k.length));
  return rows.map(([k, v]) => `  ${k.padEnd(w)}  ${v}`).join("\n");
};

/** Counts plus the first MAX_REJECTS_SHOWN reject reasons (grouped, with line numbers). Never prints contact ids, names or emails. */
export function formatReport(r: MemberImportReport): string {
  const n = (v: unknown) => (typeof v === "number" ? v : 0);
  const rows: [string, string | number][] = [
    ["mode", `${r.dry_run ? "DRY RUN (nothing written)" : "APPLIED"}${r.partial ? ", partial file" : ""}`],
    ["rows in file", n(r.total_rows)], ["created", n(r.created)], ["updated", n(r.updated)], ["unchanged", n(r.unchanged)],
    ["deactivated", n(r.deactivated)], ["purged (inactive > 2y)", n(r.purged)],
    ["skipped non-Khadim", n(r.skipped_non_khadim)],
    ["profile updates", `${n(r.profile_updates)} (failures ${n(r.profile_update_failures)})`],
    ["rejects", (r.rejects ?? []).length],
  ];
  if (r.automatch && typeof r.automatch === "object") for (const [k, v] of Object.entries(r.automatch)) rows.push([`automatch ${k}`, typeof v === "number" || typeof v === "string" ? v : JSON.stringify(v)]);
  const out = ["MEMBERS-IMPORT", table(rows)];
  const rejects = r.rejects ?? [];
  if (rejects.length) {
    const shown = rejects.slice(0, MAX_REJECTS_SHOWN);
    out.push(`  first ${shown.length} of ${rejects.length} reject reasons:`, ...shown.map((x) => `    line ${x.line ?? "?"}: ${String(x.reason ?? "unknown").slice(0, 80)}`));
  }
  const grid = (title: string, m?: Record<string, number>) => {
    const e = Object.entries(m ?? {}).sort(([x], [y]) => x.localeCompare(y));
    if (e.length) out.push(`  ${title} (compare with the Tajneed totals in the Reporting Center):`, table(e.map(([k, v]) => [k, v] as [string, number])).replace(/^/gm, "  "));
  };
  grid("by region", r.by_region); grid("by majlis", r.by_majlis);
  return out.join("\n");
}

/** `members-import <file.csv> [--apply] [--partial]`. Dry run by default. `apply` follows the same write gate as the other writers
 *  (dev: --confirm-staging; prod: --confirm-prod <host> to select the target plus --write). The CSV is only uploaded, never printed or copied. */
export async function cmdMembersImport(a: Args, client?: LhClient): Promise<MemberImportReport> {
  const file = a.pos[1];
  if (!file) throw new Error("usage: members-import <file.csv> [--apply] [--partial] [--target dev|prod]");
  const apply = boolFlag(a, "apply");
  boolFlag(a, "partial"); // refuse a value-bearing --partial before anything is read or sent
  if (apply && !writeOk(a)) throw new SafetyError(`members-import --apply requires ${confirmHint()}`);
  if (!existsSync(file)) throw new Error(`file not found: ${file}`);
  if (statSync(file).size > MAX_MEMBER_IMPORT_BYTES) throw new Error("file is over the 10 MB import limit");
  const c = client ?? (() => { process.env.LH_API_BASE = currentTarget().apiBase; return LhClient.fromEnv({ ...process.env, LH_ORG_SLUG: orgSlug() }, { delayMs: 0, maxRetries: 0 }); })();
  const form = new FormData();
  form.set("file", new Blob([readFileSync(file)], { type: "text/csv" }), basename(file));
  try {
    const report = await c.request<MemberImportReport>("POST", "/mka/members/import", { query: importQuery(a, c.orgSlug), form, timeoutMs: 300_000 });
    console.log(formatReport(report));
    return report;
  } catch (e) {
    if (e instanceof LhHttpError) {
      const hint = e.status === 403 ? " (admin session or an org API token with Full Access is required)" : e.status === 413 ? " (file over 10 MB)" : e.status === 422 ? ` (${(e.detail ?? "").replace(/\S+@\S+/g, "<email>").slice(0, 120)})` : "";
      throw new Error(`HTTP ${e.status}${hint}`);
    }
    throw e;
  }
}
