// Failed API requests in the browser console (api.js logFailure): server errors and requests with no answer are
// written with the method, a path without its query string or tokens, and the API's request ID. Nothing is sent
// anywhere, and 4xx answers (shown on screen) are not logged.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const { consolePath, logFailure } = await import("./api.js");

function captureConsole(run) {
  const original = console.error;
  const calls = [];
  console.error = (...args) => calls.push(args.join(" "));
  try {
    run();
  } finally {
    console.error = original;
  }
  return calls;
}

const answer = (status, id) => ({ status, headers: { get: (name) => (name === "X-Request-ID" ? id : null) } });

test("a server error is logged with its reference; a normal refusal is not", () => {
  const calls = captureConsole(() => {
    logFailure("GET", "/leads/12", answer(500, "6f1c2a9e0b7d4e21"));
    logFailure("POST", "/auth/login", answer(401, "aaaa1111bbbb2222"));
    logFailure("PUT", "/leads/12", answer(422, "cccc3333dddd4444"));
    logFailure("GET", "/home", null, { name: "TimeoutError" });
  });
  assert.deepEqual(calls, [
    "API request failed: GET /leads/12 status 500 reference 6f1c2a9e0b7d4e21",
    "API request failed: GET /home no answer (TimeoutError) ",
  ]);
});

test("paths in the console carry no query string or token", () => {
  assert.equal(consolePath("/emails/attachments/5?token=eyJ1aWQiOjJ9.c2ln"), "/emails/attachments/5");
  assert.equal(consolePath("/auth/password-link/Zk3_9qLmNoPq"), "/auth/password-link/[redacted]");
  assert.equal(consolePath("/public/t/c/abc123/k9"), "/public/t/c/[redacted]");
  assert.equal(consolePath("/leads/page?view=mine&q=Northwind"), "/leads/page");
});

test("the console logging never calls an outside address", () => {
  const api = readFileSync(new URL("./api.js", import.meta.url), "utf8");
  const helper = api.slice(api.indexOf("export function consolePath"), api.indexOf("function checkLogin"));
  assert.ok(helper.includes("console.error"));
  assert.doesNotMatch(helper, /fetch\(|sendBeacon|XMLHttpRequest|https?:\/\//);
});

// nginx's error log writes the whole request line when the API is down, so a login token must never be in an address.
// The runtime check with real nginx is frontend/tests/nginx-token-logging.sh; this keeps the pieces in place.
test("the login token is never put in a web address, and nginx refuses one there before proxying", () => {
  const api = readFileSync(new URL("./api.js", import.meta.url), "utf8");
  assert.doesNotMatch(api, /[?&]token=/);
  const email = readFileSync(new URL("./Email.jsx", import.meta.url), "utf8");
  assert.match(email, /api\.downloadEmailAttachment\(/); // fetched with the login header
  assert.doesNotMatch(email, /attachmentUrl|href=\{api\./);
  const nginx = readFileSync(new URL("../nginx.conf", import.meta.url), "utf8");
  assert.match(nginx, /if \(\$args ~\* "\(\^\|&\)token="\) \{\s*return 400;/);
  assert.match(nginx, /add_header X-Request-ID \$request_id always;/);
  const start = nginx.indexOf("log_format crm_safe");
  const format = nginx.slice(start, nginx.indexOf(";", start));
  assert.doesNotMatch(format, /\$request\b|\$request_uri|\$args|\$query_string/); // never the query string
  assert.match(format, /rid=\$request_id/);
});
