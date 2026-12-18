import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { PRIVACY_CLASSES } from "../components/mka/PrivacyBoundary.tsx";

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
