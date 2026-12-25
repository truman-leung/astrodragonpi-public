#!/usr/bin/env node
/* Capture every ADP web-app screen from the mock server with Playwright WebKit.
 *
 * Called by tests/webapp_ui/shots.py (which starts the mock server and builds the
 * comparison sheets). Writes <out>/live/<Mockup>.png (780x1688 = 390x844 CSS at 2x)
 * and <out>/manifest.json with per-screen text/placement checks and layout metrics.
 *
 * Manual run:
 *   python3 tests/webapp_ui/mock_server.py --port 8099 &
 *   node tests/webapp_ui/shots_capture.mjs --base-url http://127.0.0.1:8099 \
 *        --out /tmp/adp-ui-shots --playwright-module /tmp/adp-ui-shots/node_modules
 */

import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const args = new Map();
for (let i = 2; i < process.argv.length; i += 1) {
  const key = process.argv[i];
  if (key.startsWith('--')) args.set(key.slice(2), process.argv[i + 1]);
}
const baseUrl = (args.get('base-url') || 'http://127.0.0.1:8099').replace(/\/$/, '');
const outDir = args.get('out') || '/tmp/adp-ui-shots';
const moduleRoot = args.get('playwright-module') || process.env.ADP_PLAYWRIGHT_MODULE || '/tmp/adp-ui-shots/node_modules';
const liveDir = path.join(outDir, 'live');
mkdirSync(liveDir, { recursive: true });

const require = createRequire(import.meta.url);
let playwright;
try {
  playwright = require(path.join(moduleRoot, 'playwright'));
} catch (error) {
  console.error(`cannot load playwright from ${moduleRoot}: ${error.message}`);
  process.exit(2);
}

/* screen id (route alias used by ?screen=) -> mockup basename, expected text,
 * Where am I? expectations and what the approved mockup shows. */
const SCREENS = [
  { screen: 'tonight', mockup: 'Main', text: ['Pi clock', 'Preflight', 'Ekos & PHD2', 'Platform at START'], where: { count: 0 }, settle: 700 },
  { screen: 'align-slew', mockup: 'AlignRunning', text: ['Frames before (A)', 'Slewing', 'Where am I?'], where: { count: 1, enabled: false, reason: 'Available after the slew: the field is moving' }, stopMockup: true, settle: 700 },
  { screen: 'align-result', mockup: 'AlignResult', text: ['Pole error', 'RAISE the north end', 'I moved the base'], where: { count: 0 }, settle: 700 },
  { screen: 'align-watch', mockup: 'AlignWatch', text: ['Latest reading', 'I slewed', 'Where am I?'], where: { count: 1, enabled: true, caption: 'uses burst 6' }, settle: 700 },
  { screen: 'align-timelapse', mockup: 'AlignTimelapse', text: ['Recent capture folders', 'north-3', 'Hint', 'Where am I?', 'Pick a folder to solve'], where: { count: 1, enabled: true }, settle: 700 },
  { screen: 'focus', mockup: 'Focus', text: ['Frame rate', 'HFR', 'Where am I?', 'Stop live view'], where: { count: 1, enabled: true }, settle: 1800 },
  { screen: 'image-setup', mockup: 'ImageSetup', text: ['New sequence', 'Target', 'Start sequence'], where: { count: 0 }, settle: 700 },
  { screen: 'image-saved', mockup: 'ImageSaved', text: ['Saved', 'Copy as quick sequence', 'M57 lights'], where: { count: 0 }, settle: 700 },
  { screen: 'image-running', mockup: 'ImageRunning', text: ['of 45 frames', 'Stop sequence', 'New sequence'], where: { count: 0 }, scenario: 'preview', settle: 900,
    clicks: [{ selector: 'button[data-action="load-previews"]', settle: 1600 }] },
  { screen: 'mount', mockup: 'Mount', text: ['Nudge armed', 'Hold WEST', 'Where am I?'], where: { count: 1, enabled: true, width: 258 }, stopMockup: true, settle: 900,
    clicks: [{ selector: 'button[data-action="mount-step"][data-dir="east"][data-arcsec="60"]', settle: 4800 }] },
  { screen: 'guide', mockup: 'Guide', text: ['RMS RA', 'Auto-select star', 'Stop'], where: { count: 0 }, settle: 700 },
  { screen: 'monitor', mockup: 'Monitor', text: ['More', 'Alerts', 'Help'], where: { count: 0 }, settle: 900 },
  { screen: 'jobs', mockup: 'Jobs', text: ['Jobs', 'REFUSED', 'preflight'], where: { count: 0 }, settle: 900 },
  { screen: 'end', mockup: 'EndOfNight', text: ['End of night', 'Free the SSD', 'Shut down Pi'], where: { count: 0 }, settle: 700 },
  { screen: 'whereami', mockup: 'WhereAmI', text: ['Where am I?', 'Sync Ekos to this position', 'Nearby'], where: { count: 0 }, settle: 900 },
  { screen: 'help', mockup: 'Help', text: ['ADP web app — usage guide', 'First time: install on the iPhone'], where: { count: 0 }, settle: 800 },
];

function layoutProbe() {
  const rectOf = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: +r.x.toFixed(1), y: +r.y.toFixed(1), w: +r.width.toFixed(1), h: +r.height.toFixed(1), bottom: +r.bottom.toFixed(1), right: +r.right.toFixed(1) };
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden';
  };
  const text = (el) => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const intersects = (a, b) => Boolean(a && b && a.x < b.right && b.x < a.right && a.y < b.bottom && b.y < a.bottom);
  const screenNode = document.querySelector('#screen');
  const tabs = document.querySelector('.tabs');
  const stop = document.querySelector('#stop-button');
  const tabsRect = rectOf(tabs);
  const stopVisible = stop ? !stop.hidden && visible(stop) : false;
  const stopRect = stopVisible ? rectOf(stop) : null;
  const screenChildren = [...screenNode.children].map((el) => ({ cls: String(el.className || el.tagName), rect: rectOf(el) }));
  const controls = [...document.querySelectorAll('#screen button, #screen input, #screen select, .tabs .tab, #stop-button')].filter(visible);
  const small = controls
    .map((el) => ({ tag: el.tagName.toLowerCase(), cls: String(el.className || ''), text: text(el).slice(0, 40), rect: rectOf(el) }))
    .filter((item) => item.rect.w < 44 || item.rect.h < 44)
    .map((item) => ({ tag: item.tag, cls: item.cls, label: item.text, w: item.rect.w, h: item.rect.h }));
  const covered = controls
    .filter((el) => el !== stop && el !== tabs && stopVisible)
    .filter((el) => intersects(rectOf(el), stopRect))
    .map((el) => ({ cls: String(el.className || ''), label: text(el).slice(0, 40), rect: rectOf(el), overlap: true }));
  const wheres = [...document.querySelectorAll('.where-button')].map((el) => {
    const reason = el.nextElementSibling && el.nextElementSibling.classList.contains('where-reason') ? text(el.nextElementSibling) : '';
    return {
      text: text(el),
      disabled: Boolean(el.disabled),
      width: rectOf(el).w,
      rect: rectOf(el),
      reason,
      caption: text(el.querySelector('.caption') || { innerText: '' }),
      overlapsStop: intersects(rectOf(el), stopRect),
    };
  });
  const liveView = document.querySelector('.live-view');
  const liveStop = [...document.querySelectorAll('#screen button')].find((el) => text(el) === 'Stop live view');
  const page = document.documentElement;
  return {
    viewport: { w: innerWidth, h: innerHeight, dpr: devicePixelRatio },
    tokens: {
      bg: getComputedStyle(document.body).backgroundColor,
      ink: getComputedStyle(document.body).color,
      cssBg: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),
      cssInk: getComputedStyle(document.documentElement).getPropertyValue('--ink').trim(),
      cssSecondary: getComputedStyle(document.documentElement).getPropertyValue('--secondary').trim(),
    },
    pageScroll: { w: page.scrollWidth, h: page.scrollHeight, clientW: page.clientWidth, clientH: page.clientHeight },
    screenNode: { rect: rectOf(screenNode), scrollHeight: screenNode.scrollHeight, clientHeight: screenNode.clientHeight, scrollTop: screenNode.scrollTop },
    stop: { visible: stopVisible, rect: stopRect },
    tabs: { rect: tabsRect, active: text(document.querySelector('.tab.on')) || null },
    where: wheres,
    liveView: liveView ? { rect: rectOf(liveView), cssHeight: getComputedStyle(liveView).height } : null,
    liveStopRect: liveStop ? rectOf(liveStop) : null,
    children: screenChildren,
    smallTargets: small,
    controlsCoveredByStop: covered,
  };
}

const browser = await playwright.webkit.launch();
const context = await browser.newContext({
  viewport: { width: 390, height: 844 },
  deviceScaleFactor: 2,
  isMobile: true,
  hasTouch: true,
  colorScheme: 'dark',
  locale: 'en-US',
  timezoneId: 'America/New_York',
  reducedMotion: 'reduce',
  userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1',
});

const manifest = [];
for (const cfg of SCREENS) {
  const shotPath = path.join(liveDir, `${cfg.mockup}.png`);
  const url = `${baseUrl}/?screen=${cfg.screen}${cfg.scenario ? `&scenario=${cfg.scenario}` : ''}`;
  const entry = { screen: cfg.screen, mockup: cfg.mockup, url, shot: shotPath, ok: false, checks: [], pageErrors: [], consoleErrors: [], metrics: null, error: null };
  const page = await context.newPage();
  page.on('pageerror', (error) => entry.pageErrors.push(String(error.message || error)));
  page.on('console', (msg) => { if (msg.type() === 'error') entry.consoleErrors.push(msg.text()); });
  const check = (name, ok, detail = '') => entry.checks.push({ name, ok: Boolean(ok), detail });
  try {
    await page.goto(entry.url, { waitUntil: 'load', timeout: 15000 });
    await page.waitForFunction(() => document.querySelectorAll('#screen > *').length > 0, null, { timeout: 5000 });
    await page.waitForFunction(() => /\d/.test((document.querySelector('#cpu-chip span') || {}).textContent || ''), null, { timeout: 5000 });
    await page.evaluate(() => document.fonts && document.fonts.ready);
    await page.waitForFunction(
      (wanted) => {
        const body = ((document.querySelector('#screen') || {}).innerText || '').toLowerCase();
        return wanted.every((needle) => body.includes(needle.toLowerCase()));
      },
      cfg.text,
      { timeout: 6000 },
    );
    check('renders expected text', true, cfg.text.join(' · '));
    await page.waitForTimeout(cfg.settle ?? 600);
    if (cfg.clicks) {
      // Interactions the screen needs to show its result (Refresh; one mount step for the
      // last-step line). Sequenced: each click settles before the next.
      for (const step of cfg.clicks) {
        await page.locator(step.selector).click();
        await page.waitForTimeout(step.settle ?? 900);
      }
    }
    await page.evaluate(() => { const node = document.querySelector('#screen'); if (node) node.scrollTop = 0; });
    entry.metrics = await page.evaluate(layoutProbe);
    await page.screenshot({ path: shotPath, fullPage: false, animations: 'disabled', caret: 'hide' });
  } catch (error) {
    entry.error = String(error.message || error).split('\n')[0];
    check('renders expected text', false, entry.error);
    try { await page.screenshot({ path: shotPath, fullPage: false }); } catch { /* page is gone */ }
  }

  if (entry.metrics) {
    const m = entry.metrics;
    const wheres = m.where;
    check('Where am I? count', wheres.length === cfg.where.count, `expected ${cfg.where.count}, got ${wheres.length}`);
    if (cfg.where.count) {
      const button = wheres[0];
      if (typeof cfg.where.enabled === 'boolean') check('Where am I? enabled', button.disabled === !cfg.where.enabled, `disabled=${button.disabled}`);
      if (cfg.where.reason) check('Where am I? reason', button.reason.includes(cfg.where.reason), button.reason || '(no reason)');
      if (cfg.where.caption) check('Where am I? caption', button.caption.includes(cfg.where.caption), button.caption || '(no caption)');
      if (cfg.where.width) check('Where am I? width', Math.abs(button.width - cfg.where.width) <= 1, `${button.width} px (expected ${cfg.where.width})`);
      check('Where am I? not under STOP', !button.overlapsStop);
    }
    if (m.liveView) check('live view height', Math.abs(m.liveView.rect.h - 250) <= 2, `${m.liveView.rect.h} px used of 250 px CSS (flex-shrunk)`);
    if (m.stop.visible) check('STOP inside viewport', m.stop.rect && m.stop.rect.bottom <= m.viewport.h, m.stop.rect ? JSON.stringify(m.stop.rect) : 'no rect');
    check('no horizontal overflow', m.pageScroll.w <= m.viewport.w, `${m.pageScroll.w} > ${m.viewport.w}` ? `${m.pageScroll.w}px page width` : '');
    check('no page errors', entry.pageErrors.length === 0, entry.pageErrors.join(' | '));
  }
  entry.ok = entry.checks.every((c) => c.ok);
  manifest.push(entry);
  console.log(`${entry.ok ? 'PASS' : 'FAIL'} ${cfg.mockup}${entry.error ? ` — ${entry.error}` : ''}`);
  await page.close();
}

await browser.close();
writeFileSync(path.join(outDir, 'manifest.json'), JSON.stringify(manifest, null, 2));
const failed = manifest.filter((entry) => !entry.ok);
console.log(`captured ${manifest.length - failed.length}/${manifest.length} screens ok`);
process.exit(failed.length ? 1 : 0);
