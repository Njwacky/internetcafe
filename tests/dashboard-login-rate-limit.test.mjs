import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const html = fs.readFileSync(new URL('../owner-dashboard.html', import.meta.url), 'utf8');

function fnSource(name) {
  const start = html.indexOf(`async function ${name}(`);
  assert.ok(start >= 0, name);
  const next = html.slice(start + 1).search(/\n(?:async )?function \w+\(/);
  return html.slice(start, next < 0 ? undefined : start + 1 + next);
}

test('hitting the email limit keeps the code box open and points to password sign-in', () => {
  const src = fnSource('sendEmailOtp');
  assert.match(src, /rate limit/);
  const branch = src.slice(src.indexOf('rate limit'));
  assert.match(branch, /#otpVerifyArea"\)\.classList\.remove\("hidden"\)/);
  assert.match(branch, /Email \+ password/);
});
