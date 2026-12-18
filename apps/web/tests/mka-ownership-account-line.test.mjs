import { describe, expect, test } from "bun:test";
import { accountLine } from "../components/mka/ownership/accountLine.ts";

describe("accountLine", () => {
  test("shows the masked email and the first-name initial", () => {
    expect(accountLine({ email: "m***@t***.com", initial: "U" })).toBe("m***@t***.com (first name starting with U)");
  });
  test("no initial: just the masked email", () => {
    expect(accountLine({ email: "m***@t***.com", initial: "" })).toBe("m***@t***.com");
  });
  test("nothing usable: empty", () => {
    expect(accountLine(null)).toBe("");
    expect(accountLine(undefined)).toBe("");
    expect(accountLine({ email: "  ", initial: "U" })).toBe("");
    expect(accountLine({ email: 7, initial: "U" })).toBe("");
  });
  test("never more than one initial character", () => {
    expect(accountLine({ email: "a***@b***.org", initial: "JANE" })).toBe("a***@b***.org (first name starting with J)");
  });
});
