import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../owner-dashboard.html', import.meta.url), 'utf8');

function block(startMarker, endMarker) {
  const start = html.indexOf(startMarker);
  const end = html.indexOf(endMarker, start);
  assert.ok(start >= 0 && end > start, `${startMarker} … ${endMarker}`);
  return html.slice(start, end);
}

// Real esc/attr + icon helpers from the page (not copies).
const helpers = block('function esc(v)', '// Floating tooltip');
// Minimal stand-in for the browser's textContent → innerHTML escaping used by esc().
const ctx = {
  document: {
    createElement: () => ({
      set textContent(v) { this.html = String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'); },
      get innerHTML() { return this.html; },
    }),
  },
};
vm.createContext(ctx);
vm.runInContext(helpers + '\nthis.iconBtn = iconBtn; this.ACTION_ICONS = ACTION_ICONS;', ctx);

test('key row actions are icon buttons with an accessible name and tooltip', () => {
  const out = ctx.iconBtn('copy', 'Copy key', 'btn-ghost', { copy: 'TOKEN"<x>' });
  assert.match(out, /^<button type="button" class="btn btn-ghost btn-sm btn-icon"/);
  assert.match(out, /aria-label="Copy key"/);
  assert.match(out, /data-tip="Copy key"/);
  assert.match(out, /<svg [^>]*aria-hidden="true"/);
  // Attribute values are escaped, so a key can never break out of the attribute.
  assert.match(out, /data-copy="TOKEN&quot;&lt;x&gt;"/);
  // No visible text label inside the button: only the SVG.
  assert.equal(out.replace(/<svg[\s\S]*<\/svg>/, '').replace(/<[^>]+>/g, '').trim(), '');
});

test('every action used by the keys table has an icon', () => {
  for (const name of ['copy', 'repair', 'whatsapp', 'pausePc', 'resumePc', 'trash', 'pauseKey', 'resumeKey', 'addPc']) {
    assert.match(ctx.ACTION_ICONS[name], /^<svg viewBox="0 0 24 24"/, name);
  }
});

test('keys table no longer renders text buttons for these actions', () => {
  const render = block('function renderKeysTable', '/* ---------------- render: requests');
  for (const label of ['>Copy key<', '>Repair signature<', '>WhatsApp<', '>Pause PC<', '>Resume PC<',
                       '>Delete PC data<', '>Pause key<', '>Resume key<']) {
    assert.ok(!render.includes(label), label);
  }
  for (const [icon, data] of [['copy', 'copy'], ['repair', 'repair-signature'], ['whatsapp', 'wa'],
                              ['addPc', 'add-pcs'],
                              ['pausePc', 'pause-machine'], ['resumePc', 'pause-machine'], ['trash', 'delete-machine'],
                              ['pauseKey', 'revoke'], ['resumeKey', 'revoke']]) {
    assert.match(render, new RegExp(`iconBtn\\("${icon}", "[^"]+", "[^"]+", \\{[^}]*"?${data}"?:`), icon);
  }
  // No leftover text "Delete PC data" / "Pause key" buttons anywhere on the page.
  assert.ok(!/<button[^>]*>(Delete PC data|Pause key|Resume key)<\/button>/.test(html));
});

test('tooltip is fixed-position (never clipped by scrolling tables) and installed once', () => {
  assert.match(html, /\.tip\{position:fixed;/);
  assert.equal(html.match(/^installTooltips\(\);$/gm).length, 1);
  // Handlers use closest(), so clicks on the SVG inside a button still work.
  for (const sel of ['[data-copy]', '[data-repair-signature]', '[data-wa]', '[data-pause-machine]',
                     '[data-delete-machine]', '[data-revoke]', '[data-add-pcs]']) {
    assert.ok(html.includes(`e.target.closest("${sel}")`), sel);
  }
});

test('Update — add PCs pre-fills the issue form and clears the machine list', () => {
  assert.ok(html.includes('onclick="prepAddPcs()"'), 'header Update button');
  assert.ok(html.includes('e.target.closest("[data-add-pcs]")'), 'row click handler');
  const fn = block('function prepAddPcs', '/* ---------------- issue keys');
  // Pre-fill from the clicked row's key, then empty the Machine ID box for new IDs.
  assert.match(fn, /\$\("#genCustomer"\)\.value = key\.customer/);
  assert.match(fn, /\$\("#genShopId"\)\.value = key\.shop_id/);
  assert.match(fn, /\$\("#genMachines"\)\.value = ""/);
  assert.match(fn, /toast\(/);
});
