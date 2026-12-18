import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { PORTAL_PRIVACY_CLASSES, PRIVACY_CLASSES } from "../components/mka/PrivacyBoundary.tsx";

// L4: roster, member-report, claim-queue, goals and ownership pages must stay out of PostHog autocapture and replay.
const PAGES = [
  "app/orgs/[orgslug]/dash/compliance/members/page.tsx", // roster, member report, claim queue
  "app/orgs/[orgslug]/dash/compliance/page.tsx",
  "app/orgs/[orgslug]/dash/goals/page.tsx",
  "app/orgs/[orgslug]/dash/goals/[programuuid]/page.tsx",
  "app/orgs/[orgslug]/dash/goals/[programuuid]/settings/page.tsx",
  "app/orgs/[orgslug]/mka/ownership/page.tsx",
];

describe("PrivacyBoundary", () => {
  test("opts out of autocapture and replay and masks text", () => {
    const classes = PRIVACY_CLASSES.split(" ");
    expect(classes).toContain("ph-no-capture");
    expect(classes).toContain("ph-mask");
  });
  test.each(PAGES)("%s wraps its content in the boundary", (page) => {
    const src = readFileSync(new URL(`../${page}`, import.meta.url), "utf8");
    expect(src).toContain("@components/mka/PrivacyBoundary");
    expect(src).toMatch(/<PrivacyBoundary>[\s\S]*<\/PrivacyBoundary>/);
  });
});

// Radix dialogs and selects render into document.body, OUTSIDE the boundary wrapper, so autocapture would still see
// their clicks and text. Every portaled content in the goals and compliance components carries the classes itself.
const PORTALED = [
  "components/mka/goals/DepartmentHome.tsx",
  "components/mka/goals/NewProgramDialog.tsx",
  "components/mka/goals/ProgramCard.tsx",
  "components/mka/goals/ProgramReport.tsx",
  "components/mka/goals/ProgramSettings.tsx",
  "components/mka/compliance/CyclePicker.tsx",
  "components/mka/compliance/LearnersPanel.tsx",
  "components/mka/compliance/RemindDialog.tsx",
];

describe("portaled content", () => {
  test.each(PORTALED)("%s marks every portaled content", (file) => {
    const src = readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
    const tags = [...src.matchAll(/<(DialogContent|SelectContent|TooltipContent)\b[^>]*>/g)].map((m) => m[0]);
    expect(tags.length).toBeGreaterThan(0);
    for (const tag of tags) expect(tag).toContain("PORTAL_PRIVACY_CLASSES");
    expect(src).toContain("PORTAL_PRIVACY_CLASSES");
  });
  test("the portal classes keep the box (no `contents`)", () => {
    expect(PORTAL_PRIVACY_CLASSES.split(" ")).toEqual(["ph-no-capture", "ph-mask"]);
  });
});
