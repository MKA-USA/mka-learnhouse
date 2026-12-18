import { describe, expect, test } from "bun:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import MkaMemberImportReport, { groupRejects } from "../components/mka/members/MkaMemberImportReport.tsx";

const base = {
  dry_run: true, partial: false, import_id: null, total_rows: 120, created: 5, updated: 7, unchanged: 100,
  deactivated: 3, purged: 0, skipped_non_khadim: 2, by_region: { East: 10, West: 40 }, by_majlis: { A: 1, B: 9 },
  rejects: [], profile_updates: 4, profile_update_failures: 1, automatch: null,
};
const render = (over = {}) => renderToStaticMarkup(React.createElement(MkaMemberImportReport, { report: { ...base, ...over } }));

describe("import report", () => {
  test("groups rejects by reason, largest first", () => {
    const g = groupRejects([
      { line: 2, contact_id: "X1", reason: "bad email" },
      { line: 3, contact_id: "X2", reason: "missing majlis" },
      { line: 4, contact_id: "X3", reason: "bad email" },
    ]);
    expect(g).toEqual([{ reason: "bad email", count: 2 }, { reason: "missing majlis", count: 1 }]);
  });
  test("never renders contact_id; shows line and reason", () => {
    const html = render({ rejects: [{ line: 7, contact_id: "SECRET-003xx", reason: "bad email" }] });
    expect(html).not.toContain("SECRET-003xx");
    expect(html).toContain("Line 7: bad email");
  });
  test("header reflects dry run vs applied", () => {
    expect(render()).toContain("Dry run — nothing was written");
    expect(render({ dry_run: false })).toContain("Applied");
  });
  test("regions sorted by count desc", () => {
    const html = render();
    expect(html.indexOf("West")).toBeLessThan(html.indexOf("East"));
  });
  test("only first 50 rejects are listed", () => {
    const rejects = Array.from({ length: 60 }, (_, i) => ({ line: i + 2, contact_id: "c", reason: "r" }));
    const html = render({ rejects });
    expect(html).toContain("Line 51: r");
    expect(html).not.toContain("Line 52: r");
  });
});
