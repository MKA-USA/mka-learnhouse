import { describe, expect, test } from "bun:test";
import {
  allowedActions, blockingError, emptyForm, errorText, filterOutstanding, formFrom, formsEqual, groupCampaigns, launchText,
  nextSendText, parseEmails, payloadFrom, peopleText, progressText, sendSummary, sendUntilDone, statusLabel, validateForm,
} from "../components/mka/campaigns/logic.ts";
import { CampaignsApiError } from "../services/mka/campaigns.ts";

const campaign = (o = {}) => ({
  campaign_uuid: "campaign_1", name: "January", subject: "Finish", intro: "", course_ids: [1, 2],
  people: { departments: [], levels: ["national"], roles: [] }, schedule: "ramp", escalation_emails: [],
  escalation_dates: [], status: "draft", department: null, review_note: null, version: 3, next_send: null, sending: "on",
  unusable_course_ids: [], courses: [], audience_count: 32, to_email_count: 30, finished_count: 2, ...o,
});
const admin = { can_view: true, is_admin: true, view_all: true, department: null };
const head = { can_view: true, is_admin: false, view_all: false, department: "maal" };
const viewer = { can_view: true, is_admin: false, view_all: true, department: null };
const form = (o = {}) => ({ ...emptyForm(), name: "N", subject: "S", course_ids: [1], ...o });

describe("status and actions", () => {
  test("labels", () => {
    expect(statusLabel("pending_approval")).toBe("Waiting for approval");
    expect(statusLabel("draft")).toBe("Draft");
  });
  test("head on own draft", () => {
    expect(allowedActions(campaign({ department: "maal" }), head)).toEqual(["edit", "preview", "test", "submit"]);
  });
  test("head on a submitted or running campaign may edit, never launch", () => {
    for (const status of ["pending_approval", "active", "paused"])
      expect(allowedActions(campaign({ department: "maal", status }), head)).toEqual(["edit", "preview", "test"]);
  });
  test("a viewing head (Aitmad) gets nothing on another department's campaign", () => {
    expect(allowedActions(campaign({ department: "tabligh" }), { ...head, view_all: true })).toEqual([]);
    expect(allowedActions(campaign({ department: null }), { ...head, view_all: true })).toEqual([]);
  });
  test("admin on pending", () => {
    expect(allowedActions(campaign({ status: "pending_approval" }), admin))
      .toEqual(["edit", "preview", "test", "launch", "return", "cancel"]);
  });
  test("admin on active, paused and ended", () => {
    expect(allowedActions(campaign({ status: "active" }), admin))
      .toEqual(["edit", "preview", "test", "send_now", "pause", "cancel"]);
    expect(allowedActions(campaign({ status: "paused" }), admin))
      .toEqual(["edit", "preview", "test", "resume", "cancel"]);
    expect(allowedActions(campaign({ status: "finished" }), admin)).toEqual([]);
    expect(allowedActions(campaign({ status: "cancelled" }), admin)).toEqual([]);
  });
  test("a viewer gets none", () => expect(allowedActions(campaign(), viewer)).toEqual([]));
});

describe("text", () => {
  test("launchText counts", () => {
    expect(launchText(32, 2)).toBe("Email 32 people about 2 courses?");
    expect(launchText(1, 1)).toBe("Email 1 person about 1 course?");
  });
  test("nextSendText", () => {
    const at = (next_send, status = "active") => nextSendText(campaign({ next_send, status }), "2027-01-31");
    expect(at("2027-01-31")).toBe("Today");
    expect(at("2027-02-01")).toBe("Tomorrow");
    expect(at("2027-02-02")).toBe("Tue, Feb 2");
    expect(at(null)).toBe("No more sends");
    expect(at(null, "draft")).toBe("Not scheduled");
    expect(at(null, "paused")).toBe("Paused");
    expect(nextSendText(campaign({ next_send: "2027-01-31", status: "active", sending: "off" }), "2027-01-31")).toBe("Email is off");
  });
  test("peopleText", () => {
    const names = { departments: [{ key: "maal", label: "Maal" }], levels: [{ key: "national", label: "National" }], roles: [] };
    expect(peopleText({ departments: [], levels: [], roles: [] }, names)).toBe("Everyone these courses are required for");
    expect(peopleText({ departments: ["maal"], levels: ["national"], roles: ["x_y"] }, names)).toBe("National · Maal · X Y");
  });
  test("progressText", () => {
    expect(progressText({ status: "not_started", lessons_done: 0, lessons_total: 4 })).toBe("Not started");
    expect(progressText({ status: "in_progress", lessons_done: 1, lessons_total: 4 })).toBe("1 of 4 lessons");
    expect(progressText({ status: "signoff_needed", lessons_done: 4, lessons_total: 4 })).toBe("Needs sign-off");
  });
});

describe("list groups", () => {
  test("waiting first, then running, drafts, ended; empty groups are left out", () => {
    const all = ["finished", "draft", "active", "pending_approval", "paused"].map((status, i) => campaign({ status, campaign_uuid: `c${i}` }));
    const groups = groupCampaigns(all);
    expect(groups.map((g) => g.title)).toEqual(["Waiting for approval", "Running", "Drafts", "Ended"]);
    expect(groups[1].items.map((c) => c.status)).toEqual(["active", "paused"]);
    expect(groupCampaigns([campaign()]).map((g) => g.title)).toEqual(["Drafts"]);
  });
});

describe("form", () => {
  test("round trip drops nothing and adds no unknown keys", () => {
    const c = campaign({ escalation_emails: ["a@mkausa.org"], escalation_dates: ["2027-01-20"] });
    expect(payloadFrom(formFrom(c))).toEqual({
      name: "January", subject: "Finish", intro: "", course_ids: [1, 2],
      people: { departments: [], levels: ["national"], roles: [] }, schedule: "ramp",
      escalation_emails: ["a@mkausa.org"], escalation_dates: ["2027-01-20"],
    });
    expect(formsEqual(formFrom(c), formFrom(campaign({ escalation_emails: ["a@mkausa.org"], escalation_dates: ["2027-01-20"] })))).toBe(true);
    expect(formsEqual(formFrom(c), { ...formFrom(c), name: "Other" })).toBe(false);
  });
  test("parseEmails splits, trims, lowercases, dedupes", () => {
    expect(parseEmails(" A@mkausa.org, b@mkausa.org\na@mkausa.org; ")).toEqual(["a@mkausa.org", "b@mkausa.org"]);
  });
  test("validation", () => {
    expect(validateForm(form())).toEqual({});
    expect(Object.keys(validateForm(emptyForm()))).toEqual(["name", "course_ids"]);
    expect(validateForm(form({ name: "  " })).name).toMatch(/name/i);
    expect(validateForm(form({ course_ids: [1, 2, 3, 4, 5, 6, 7, 8, 9] })).course_ids).toMatch(/8/);
    expect(validateForm(form({ escalation: "x@gmail.com" })).escalation).toMatch(/x@gmail.com/);
    expect(validateForm(form({ escalation_dates: ["2027-01-20"] })).escalation).toMatch(/who/i);
    expect(validateForm(form({ escalation: "a@mkausa.org" }))).toEqual({});
  });
});

describe("outstanding search", () => {
  const rows = [
    { email: "motamid@mkausa.org", role_title: "Motamid", department: null, group: "never_signed_in", courses: [{ title: "Cyber" }] },
    { email: "maal@mkausa.org", role_title: "Mohtamim Maal", department: "maal", group: "in_progress", courses: [{ title: "Foundation" }] },
  ];
  test("matches every word across email, role, department and course", () => {
    expect(filterOutstanding(rows, "  ", "")).toHaveLength(2);
    expect(filterOutstanding(rows, "MOHTAMIM found", "").map((r) => r.email)).toEqual(["maal@mkausa.org"]);
    expect(filterOutstanding(rows, "", "never_signed_in").map((r) => r.email)).toEqual(["motamid@mkausa.org"]);
  });
});

const batch = (o = {}) => ({
  sent: 0, failed: 0, remaining: 0, escalations: 0, paused: 0, finished: 0, errors: 0, already_handled: 0, failed_today: 0,
  left_out: 0, unconfirmed: 0, stop_reason: null, ...o,
});

describe("sendUntilDone", () => {
  const stepper = (...answers) => { let i = 0; const step = async () => answers[i++]; return [step, () => i]; };
  test("repeats while people remain and adds up", async () => {
    const [step, calls] = stepper(batch({ sent: 50, failed: 1, remaining: 30 }), batch({ sent: 30, failed_today: 1 }));
    expect(await sendUntilDone(step)).toEqual(batch({ sent: 80, failed: 1 }));
    expect(calls()).toBe(2);
  });
  test("goes on for leaders when a limit was hit with nobody remaining", async () => {
    const [step, calls] = stepper(batch({ sent: 40, stop_reason: "send_cap_reached" }), batch({ escalations: 2 }));
    expect(await sendUntilDone(step)).toEqual(batch({ sent: 40, escalations: 2 }));
    expect(calls()).toBe(2);
  });
  test("stops when a call makes no progress", async () => {
    const [step, calls] = stepper(batch({ sent: 5, remaining: 3 }), batch({ remaining: 3 }), batch({ sent: 9 }));
    expect(await sendUntilDone(step)).toEqual(batch({ sent: 5, remaining: 3 }));
    expect(calls()).toBe(2);
  });
  test("an error after some sends keeps the count of what went out", async () => {
    let n = 0;
    const out = sendUntilDone(async () => { if (n++) throw new Error("down"); return batch({ sent: 5, escalations: 2, remaining: 3 }); });
    await expect(out).rejects.toMatchObject({ sentBefore: 7 });
  });
});

describe("sendSummary", () => {
  const say = (o) => sendSummary(batch(o));
  test("success only when nobody who is due was missed", () => {
    expect(say({ sent: 30 })).toEqual({ ok: true, text: "30 emails sent." });
    expect(say({ already_handled: 4 })).toEqual({ ok: true, text: "Everyone due today has already been emailed." });
    expect(say({})).toEqual({ ok: true, text: "Nobody else is due an email today." });
    for (const k of ["failed", "remaining", "paused", "errors", "failed_today", "left_out", "unconfirmed"]) {
      expect([k, say({ sent: 30, [k]: 1 }).ok]).toEqual([k, false]);
    }
    expect(say({ stop_reason: "time_budget_reached" }).ok).toBe(false);
  });
  test("says what happened", () => {
    expect(say({ sent: 1, escalations: 2, failed: 1, failed_today: 1 }).text)
      .toBe("1 email sent. 2 updates to leaders sent. 2 failed today. Ilm tries them again tomorrow.");
    expect(say({ broken_courses: 1 })).toEqual({ ok: false, text: "A course in this campaign can no longer be emailed about. Fix the course or take it out of the campaign." });
    expect(say({ paused: 1 }).text).toMatch(/^The campaign paused itself/);
    expect(say({ sent: 40, paused: 1 }).text).toMatch(/^40 emails sent\. The campaign paused itself/);
  });
});

describe("blockingError", () => {
  const down = new CampaignsApiError(500), gone = new CampaignsApiError(404), out = new CampaignsApiError(401);
  test("a failed refresh keeps the page, unless access is gone", () => {
    expect(blockingError({ error: down, data: undefined })).toBe(down);
    expect(blockingError({ error: down, data: {} })).toBeNull();
    expect(blockingError({ error: out, data: {} })).toBeNull();
    expect(blockingError({ error: gone, data: {} })).toBe(gone);
    expect(blockingError({ error: null, data: undefined })).toBeNull();
  });
});

describe("errorText", () => {
  test("uses the API's message, or plain words", () => {
    expect(errorText(new CampaignsApiError(409, "count_changed", "x", 33))).toBe("The list of people changed. Check the new count.");
    expect(errorText(new CampaignsApiError(422, null, "Nobody matches this campaign."))).toBe("Nobody matches this campaign.");
    expect(errorText(new CampaignsApiError(500, null, null))).toMatch(/went wrong/);
    expect(errorText(new TypeError("fetch failed"))).toMatch(/connection/);
  });
});
