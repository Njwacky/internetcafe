import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const html = fs.readFileSync(new URL('../owner-dashboard.html', import.meta.url), 'utf8');
const wf = fs.readFileSync(new URL('../.github/workflows/build-usb.yml', import.meta.url), 'utf8');

function fnSource(name) {
  const start = html.indexOf(`async function ${name}(`);
  assert.ok(start >= 0, name);
  const next = html.slice(start + 1).search(/\n(?:async )?function \w+\(/);
  return html.slice(start, next < 0 ? undefined : start + 1 + next);
}

test('Sync says plainly when no new version was sent to shops', () => {
  const src = fnSource('syncGithubRelease');
  // It compares against what was already live BEFORE calling the signer…
  assert.ok(src.indexOf('wasLive') < src.indexOf('callOwnerAdmin(payload)'));
  // …and never claims an update was sent when the same version was re-signed.
  assert.match(src, /already live — no new version to send/);
  assert.match(src, /bump version\.py/);
  assert.doesNotMatch(src, /Signed & synced Café Desk v\$\{res\.release\.version\}/);
});

test('pull requests warn when merging will not ship an update', () => {
  assert.match(wf, /Warn if this merge will not ship an update/);
  assert.match(wf, /gh release view "v\$ver"/);
  assert.match(wf, /::warning title=No update will ship::/);
});
