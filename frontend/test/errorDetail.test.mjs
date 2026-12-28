import assert from "node:assert/strict";
import { test } from "node:test";

import { errorDetailMessage } from "../src/api/errorDetail.ts";

test("a string detail is shown as is", () => {
  assert.equal(errorDetailMessage("Space not found", 404), "Space not found");
});

test("a validation list shows each message with its field", () => {
  const detail = [
    { type: "missing", loc: ["body", "git_url"], msg: "Field required", input: {} },
    { type: "string_too_long", loc: ["body", "options", "overview_language"], msg: "Too long" },
  ];
  assert.equal(
    errorDetailMessage(detail, 422),
    "git_url: Field required; options.overview_language: Too long",
  );
});

test("a list without usable messages falls back to the status", () => {
  assert.equal(errorDetailMessage([{ loc: ["body"] }, null, "x"], 422), "HTTP 422");
  assert.equal(errorDetailMessage([], 422), "HTTP 422");
});

test("an object detail shows its message, not [object Object]", () => {
  assert.equal(errorDetailMessage({ code: "x", message: "Try later" }, 429), "Try later");
});

test("no usable detail falls back to the status", () => {
  assert.equal(errorDetailMessage(undefined, 500), "HTTP 500");
  assert.equal(errorDetailMessage("", 502), "HTTP 502");
  assert.equal(errorDetailMessage({ code: "x" }, 400), "HTTP 400");
});
