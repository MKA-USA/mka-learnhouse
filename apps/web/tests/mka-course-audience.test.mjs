import { afterEach, describe, expect, test } from "bun:test";
import {
  DEFAULT_DRAFT, buildPayload, confirmText, draftFromState, draftsEqual, needsEnrollConfirm,
  normalizeOptions, previewText, canSave, manualGroupsText, resultText, sampleText, toggleValue, validateDraft,
  dueText, dueView, localDay, losesDueDate, DUE_LOSS_TEXT,
} from "../components/mka/course-audience/logic.ts";
import { detailText, saveCourseDue } from "../services/mka/courseAudience.ts";
import { mkaCourseAudienceEnabled } from "../services/mka/courseAudienceFlag.ts";

const rule = (o = {}) => ({ departments: [], levels: [], roles: [], ...o });
const draft = (o = {}) => ({ ...DEFAULT_DRAFT, ...o });

describe("buildPayload", () => {
  test("non-custom audiences send an empty rule, even if rule has stale values", () => {
    expect(buildPayload(draft({ audience: "everyone", mode: "required", rule: rule({ roles: ["x"] }) })))
      .toEqual({ audience: "everyone", mode: "required", rule: {} });
  });
  test("custom omits empty lists, dedupes, drops blanks", () => {
    expect(buildPayload(draft({ audience: "custom", rule: rule({ departments: ["maal", "maal", ""], levels: ["local"] }) })))
      .toEqual({ audience: "custom", mode: "optin", rule: { departments: ["maal"], levels: ["local"] } });
  });
});

describe("validateDraft", () => {
  test("custom with no filter is invalid", () => {
    expect(validateDraft(draft({ audience: "custom" }))).toMatch(/at least one/);
  });
  test("custom with a value, and non-custom, are valid", () => {
    expect(validateDraft(draft({ audience: "custom", rule: rule({ roles: ["secretary"] }) }))).toBeNull();
    expect(validateDraft(draft({ audience: "everyone" }))).toBeNull();
  });
});

describe("draft helpers", () => {
  test("draftFromState handles none/null rule", () => {
    expect(draftFromState({ audience: null })).toBeNull();
    expect(draftFromState({ audience: "officeholders", mode: "required", rule: null, usergroup_id: 1, matched_count: 3 }))
      .toEqual({ audience: "officeholders", mode: "required", rule: rule() });
  });
  test("toggleValue adds and removes", () => {
    expect(toggleValue(["a"], "b")).toEqual(["a", "b"]);
    expect(toggleValue(["a", "b"], "a")).toEqual(["b"]);
  });
  test("draftsEqual ignores irrelevant rule values for non-custom", () => {
    expect(draftsEqual(draft({ audience: "everyone", rule: rule({ roles: ["x"] }) }), draft({ audience: "everyone" }))).toBe(true);
    expect(draftsEqual(draft({ mode: "required" }), draft())).toBe(false);
    expect(draftsEqual(null, null)).toBe(true);
    expect(draftsEqual(null, draft())).toBe(false);
  });
});

describe("preview text", () => {
  const p = { matched_count: 12, would_enroll: 5, sample: [{ user_id: 1, name: "A", email: "a@x" }, { user_id: 2, name: "", email: "b@x" }] };
  test("required shows enroll count; optin says nobody enrolled", () => {
    expect(previewText(p, "required")).toBe("12 people match · 5 will be enrolled now");
    expect(previewText(p, "optin")).toContain("nobody is enrolled automatically");
    expect(previewText({ ...p, matched_count: 1 }, "optin")).toStartWith("1 person matches");
  });
  test("sampleText falls back to email and counts the rest", () => {
    expect(sampleText(p)).toBe("A, b@x and 10 more");
    expect(sampleText({ ...p, matched_count: 2 })).toBe("A, b@x");
    expect(sampleText({ ...p, sample: [] })).toBe("");
  });
  test("confirm only for required with people to enroll", () => {
    expect(needsEnrollConfirm(draft({ mode: "required" }), p)).toBe(true);
    expect(needsEnrollConfirm(draft({ mode: "optin" }), p)).toBe(false);
    expect(needsEnrollConfirm(draft({ mode: "required" }), { ...p, would_enroll: 0 })).toBe(true);
    expect(needsEnrollConfirm(draft({ mode: "required" }), null)).toBe(true);
    expect(confirmText(p)).toBe("Enroll 5 people now?");
    expect(confirmText({ ...p, would_enroll: 1 })).toBe("Enroll 1 person now?");
  });
  test("resultText", () => {
    expect(resultText({ enrolled: 3, memberships_added: 4, memberships_removed: 0, matched_count: 4 }))
      .toBe("Audience saved: 4 matched, 3 enrolled, 4 given access.");
  });
});

describe("normalizeOptions", () => {
  test("accepts object and string forms", () => {
    const o = normalizeOptions({
      departments: [{ key: "maal", name: "Maal", aka: [] }, "tarbiyyat"],
      levels: [{ key: "local", label: "Local" }],
      roles: [{ key: "naib_sadr", title: "Naib Sadr", plural: "x" }],
    });
    expect(o.departments).toEqual([{ key: "maal", label: "Maal" }, { key: "tarbiyyat", label: "Tarbiyyat" }]);
    expect(o.levels).toEqual([{ key: "local", label: "Local" }]);
    expect(o.roles).toEqual([{ key: "naib_sadr", label: "Naib Sadr" }]);
    expect(normalizeOptions(null)).toEqual({ departments: [], levels: [], roles: [] });
  });
});

describe("mkaCourseAudienceEnabled", () => {
  const VAR = "NEXT_PUBLIC_MKA_COURSE_AUDIENCE_ENABLED";
  const saved = process.env[VAR];
  const hadWindow = "window" in globalThis;
  afterEach(() => {
    saved === undefined ? delete process.env[VAR] : (process.env[VAR] = saved);
    if (!hadWindow) delete globalThis.window; else delete globalThis.window.__RUNTIME_CONFIG__;
  });
  test("server: only '1' enables", () => {
    if (hadWindow) return;
    delete process.env[VAR]; expect(mkaCourseAudienceEnabled()).toBe(false);
    process.env[VAR] = "1"; expect(mkaCourseAudienceEnabled()).toBe(true);
    process.env[VAR] = "true"; expect(mkaCourseAudienceEnabled()).toBe(false);
  });
  test("client: runtime config wins both ways", () => {
    globalThis.window = globalThis.window ?? {};
    process.env[VAR] = "0"; window.__RUNTIME_CONFIG__ = { [VAR]: "1" };
    expect(mkaCourseAudienceEnabled()).toBe(true);
    process.env[VAR] = "1"; window.__RUNTIME_CONFIG__ = { [VAR]: "0" };
    expect(mkaCourseAudienceEnabled()).toBe(false);
  });
});

describe("canSave / errors / new fields", () => {
  test("required needs a loaded preview; optin does not; invalid or clean never", () => {
    expect(canSave(draft({ mode: "required" }), false, true)).toBe(false);
    expect(canSave(draft({ mode: "required" }), true, true)).toBe(true);
    expect(canSave(draft({ mode: "optin" }), false, true)).toBe(true);
    expect(canSave(draft({ mode: "optin" }), true, false)).toBe(false);
    expect(canSave(draft({ audience: "custom" }), true, true)).toBe(false);
  });
  test("detailText handles string, 422 list, junk", () => {
    expect(detailText("nope")).toBe("nope");
    expect(detailText([{ msg: "a", loc: [] }, { msg: "b" }, {}])).toBe("a; b");
    expect(detailText(undefined)).toBe("");
  });
  test("manual groups warning and queued enrollments", () => {
    expect(manualGroupsText(0)).toBe("");
    expect(manualGroupsText(1)).toBe("1 manually linked group also restricts access");
    expect(manualGroupsText(3)).toBe("3 manually linked groups also restrict access");
    expect(resultText({ enrolled: 0, enroll_queued: 7, memberships_added: 0, memberships_removed: 0, matched_count: 7 })).toContain("7 enrollments queued");
  });
});

describe("dueText", () => {
  test("upcoming, today, past, none", () => {
    expect(dueText("2027-01-31", "2027-01-21")).toBe("Due January 31, 2027 (10 days left)");
    expect(dueText("2027-01-31", "2027-01-30")).toBe("Due January 31, 2027 (1 day left)");
    expect(dueText("2027-01-31", "2027-01-31")).toBe("Due today");
    expect(dueText("2027-01-31", "2027-02-02")).toBe("Was due January 31, 2027");
    expect(dueText(null, "2027-01-21")).toBe("No due date");
  });
  test("whole days across month, year and DST boundaries", () => {
    expect(dueText("2027-03-15", "2027-03-13")).toBe("Due March 15, 2027 (2 days left)");
    expect(dueText("2027-01-01", "2026-12-31")).toBe("Due January 1, 2027 (1 day left)");
  });
  test("localDay is the viewer's calendar date, zero padded", () => {
    expect(localDay(new Date(2027, 0, 5, 23, 59))).toBe("2027-01-05");
    expect(localDay(new Date(2027, 11, 31, 0, 0))).toBe("2027-12-31");
  });
});

describe("dueView", () => {
  const state = (o = {}) => ({ audience: "everyone", mode: "required", rule: {}, usergroup_id: 1, matched_count: 1, ...o });
  test("only for a saved required audience", () => {
    expect(dueView(undefined)).toBeNull();
    expect(dueView({ audience: null })).toBeNull();
    expect(dueView(state({ mode: "optin", due_on: "2027-01-31", can_set_due: true }))).toBeNull();
    expect(dueView(state({ due_on: "2027-01-31", can_set_due: true }))).toEqual({ dueOn: "2027-01-31", canSet: true });
  });
  test("missing fields mean no date and read-only", () => {
    expect(dueView(state())).toEqual({ dueOn: null, canSet: false });
  });
});

describe("saveCourseDue", () => {
  const realFetch = globalThis.fetch;
  afterEach(() => { globalThis.fetch = realFetch; });
  test("PUTs the date or null to the due endpoint", async () => {
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push([String(url), init.method, init.body]);
      return Response.json(JSON.parse(init.body));
    };
    expect(await saveCourseDue("course_1", "2027-01-31", "t")).toEqual({ due_on: "2027-01-31" });
    expect(await saveCourseDue("course_1", null, "t")).toEqual({ due_on: null });
    expect(calls[0][0]).toEndWith("mka/courses/course_1/audience/due");
    expect(calls.map((c) => [c[1], c[2]])).toEqual([["PUT", '{"due_on":"2027-01-31"}'], ["PUT", '{"due_on":null}']]);
  });
});

describe("losesDueDate", () => {
  test("warns only when a saved due date would be deleted", () => {
    expect(losesDueDate("2027-03-01", "optin")).toBe(true);
    expect(losesDueDate("2027-03-01", null)).toBe(true); // the audience is removed
    expect(losesDueDate("2027-03-01", "required")).toBe(false);
    expect(losesDueDate(null, "optin")).toBe(false);
    expect(losesDueDate(undefined, null)).toBe(false);
  });
  test("the warning says what is lost", () => {
    expect(DUE_LOSS_TEXT).toBe("This course's due date will be deleted, and campaigns will stop emailing people about it.");
  });
});
