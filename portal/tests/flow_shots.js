




















'use strict';
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const PW = process.env.PW_MODULES || path.resolve('node_modules');
const { chromium } = require(path.join(PW, 'playwright'));

const [, , baseArg, outArg] = process.argv;
if (!baseArg || !outArg) {
  console.error('usage: node flow_shots.js <base-url> <out-dir>');
  process.exit(2);
}
const BASE = baseArg.replace(/\/$/, '');
const OUT = path.resolve(outArg);
fs.mkdirSync(OUT, { recursive: true });

const DESK = 'Tooling / tooling';

const DESK_ID = 'n' + crypto.createHash('sha256').update('d:hub-node:/opt/demo/desks/tooling').digest('hex').slice(0, 12);
const results = [];
function check(name, ok, detail) {
  results.push({ name, ok: !!ok });
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? ': ' + detail : ''}`);
}


function smallTargets() {
  const open = document.querySelector('dialog[open]');
  const out = [];
  for (const el of (open || document).querySelectorAll('a, button, summary')) {
    if (!open && el.closest('dialog')) continue;
    if (el.checkVisibility && !el.checkVisibility({ checkVisibilityCSS: true })) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (r.width < 43.5 || r.height < 43.5) {
      out.push(`${el.tagName.toLowerCase()}${el.className ? '.' + String(el.className).split(' ')[0] : ''} ` +
               `"${(el.textContent || '').trim().slice(0, 40)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
  }
  return { count: (open || document).querySelectorAll('a, button, summary').length, small: out };
}





function arrowEnds() {
  const root = document.getElementById('flow');
  const o = root.getBoundingClientRect();
  const standIn = el => {
    let t = el;
    for (let p = el.parentElement; p; p = p.parentElement) {
      if (p.tagName === 'DETAILS' && !p.open) {
        const s = p.querySelector(':scope > summary');
        if (!(s && s.contains(t))) t = p;
      }
    }
    return t.tagName === 'DETAILS' ? t.querySelector(':scope > summary') : t;
  };
  const inside = (x, y, r) => x >= r.left - 1.5 && x <= r.right + 1.5 && y >= r.top - 1.5 && y <= r.bottom + 1.5;
  const name = el => (el.querySelector('.sname, .dname') || el).textContent.trim().slice(0, 24);
  const box = r => `[${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}]`;
  const rows = [...document.querySelectorAll('.sess > .card, details.desk > summary, .dhead')]
    .filter(row => !row.checkVisibility || row.checkVisibility())
    .map(row => ({ row, texts: [...row.children].filter(c => !c.matches('.dot')) }));
  const bad = [];
  let n = 0;
  for (const g of document.querySelectorAll('#flow-arrows g.arrow')) {
    const src = document.getElementById(g.getAttribute('data-src'));
    const dst = document.getElementById(g.getAttribute('data-dst'));
    const d = g.querySelector('path.line').getAttribute('d') || '';
    const nums = (d.match(/-?\d+(?:\.\d+)?(?:e-?\d+)?/g) || []).map(Number);
    if (!src || !dst || nums.length < 8) { bad.push(`${g.getAttribute('data-src')}>${g.getAttribute('data-dst')}: no ends`); continue; }
    n++;
    const a = standIn(src), b = standIn(dst);
    const [x1, y1] = [nums[0] + o.left, nums[1] + o.top];
    const [x2, y2] = [nums[nums.length - 2] + o.left, nums[nums.length - 1] + o.top];
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    if (!inside(x1, y1, ra)) bad.push(`${name(src)} > ${name(dst)}: starts at ${Math.round(x1)},${Math.round(y1)}, outside ${name(a)} ${box(ra)}`);
    if (!inside(x2, y2, rb)) bad.push(`${name(src)} > ${name(dst)}: ends at ${Math.round(x2)},${Math.round(y2)}, outside ${name(b)} ${box(rb)}`);
    const label = g.querySelector('text');
    if (!label || !label.textContent) continue;
    const lb = label.getBoundingClientRect();
    for (const { row, texts } of rows) {
      if (row === a || row === b) continue;
      for (const t of texts) {
        const r = t.getBoundingClientRect();
        if (r.width > 0 && r.height > 0 && lb.left < r.right && lb.right > r.left && lb.top < r.bottom && lb.bottom > r.top) {
          bad.push(`${name(src)} > ${name(dst)}: its label "${label.textContent}" ${box(lb)} lies over "${t.textContent.trim().slice(0, 24)}" ${box(r)} of ${name(row)}`);
        }
      }
    }
  }
  return { n, bad };
}


const frames = page => page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 60)))));

async function targets(page, label) {
  const t = await page.evaluate(smallTargets);
  check(`targets ${label} (${t.count})`, t.small.length === 0, t.small.join('; '));
}

async function arrows(page, label, need = 1) {
  await frames(page);
  const a = await page.evaluate(arrowEnds);
  check(`arrows ${label} (${a.n} drawn)`, a.bad.length === 0 && a.n >= need, a.bad.join('; ') || (a.n < need ? 'no arrow is drawn' : ''));
}

async function shot(page, tag, name, full = false, settle = true) {
  if (settle) await frames(page);
  await page.screenshot({ path: path.join(OUT, `${tag}-${name}.png`), fullPage: full });
}

const desk = page => page.locator(`#${DESK_ID}`);
const deskHead = page => page.locator(`#${DESK_ID} > summary`);
const queue = (page, key) => page.locator(`#q-${DESK_ID}-${key}`);
const sheet = page => page.locator('dialog#fsheet');
const toTop = (page, sel) => page.evaluate(s => window.scrollTo(0, document.querySelector(s).getBoundingClientRect().top + window.scrollY - 8), sel);

async function refreshWorld(page) {

  const r = await page.request.get(BASE + '/__world/refresh').catch(() => null);
  if (!r || !r.ok()) console.log('note: /__world/refresh is not there; the arrows show only if the data is fresh');
}

async function walk(browser, width, height, scheme) {
  const tag = `${width}-${scheme}`;
  const context = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, deviceScaleFactor: 1 });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') console.log(`note: console error (${tag}): ${m.text().slice(0, 200)}`); });
  await refreshWorld(page);
  await page.goto(BASE + '/flow');
  await page.waitForSelector('#flow-arrows g.arrow', { state: 'attached', timeout: 8000 }).catch(() => {});
  await shot(page, tag, '01-overview', true);
  await arrows(page, `${tag} on load`);
  await targets(page, `${tag} overview`);
  check(`needs-you ${tag}`, await page.locator('.you.has-needs .ybig b').innerText() === '5' &&
        await page.locator('.you > .qlist .row').count() === 5 && await page.locator('.you > .qlist .row .pri.p1').count() === 1,
        'the You box should list 5 decisions, the urgent one marked');

  const d = desk(page);
  check(`the desk is on the page ${tag}`, await d.count() === 1 && (await deskHead(page).locator('.dname').innerText()) === DESK, DESK_ID);
  if (!(await d.evaluate(el => el.open))) await deskHead(page).click();
  await toTop(page, `#${DESK_ID}`);
  const lists = page.locator(`#${DESK_ID} > .dbody > .queues > details.q`);
  check(`lists closed ${tag}`, await lists.count() >= 6 && await page.locator(`#${DESK_ID} > .dbody > .queues > details.q[open]`).count() === 0,
        `an open desk shows its ${await lists.count()} lists closed`);
  await shot(page, tag, '02-desk-open');
  await arrows(page, `${tag} desk unfolded`);
  await targets(page, `${tag} desk open`);

  const now = queue(page, 'now');
  await now.locator('summary').click();
  await now.locator('a.row').nth(2).waitFor({ timeout: 5000 }).catch(() => {});  // its lines are fetched as it opens
  await shot(page, tag, '03-list-open');
  check(`list opens ${tag}`, await now.evaluate(el => el.open) && await now.locator('a.row').count() === 3, 'Now holds 3 lines');
  await arrows(page, `${tag} list opened`);
  await targets(page, `${tag} list open`);

  const row = now.locator('a.row').first();
  await row.click();
  await sheet(page).locator('article.sheet h2').waitFor();
  await shot(page, tag, '04-item');
  check(`item pop-up ${tag}`, await sheet(page).evaluate(el => el.open && el.contains(document.activeElement)) &&
        /^#item=/.test(await page.evaluate(() => location.hash)) &&
        (await sheet(page).locator('article.sheet').innerText()).includes('example-org/toolbox#12'),
        'the dialog is open, holds the focus, the address names the item, the PR is linked');
  await targets(page, `${tag} item pop-up`);
  await sheet(page).locator('a.row', { hasText: 'gate-fix' }).first().click();
  await sheet(page).locator('article.sheet h2', { hasText: 'gate-fix' }).waitFor();
  await shot(page, tag, '05-session');
  check(`session pop-up ${tag}`, await sheet(page).locator('.fs-back').isVisible() &&
        /recent activity/i.test(await sheet(page).locator('article.sheet').innerText()), 'Back is offered; its activity is listed');
  await targets(page, `${tag} session pop-up`);
  await sheet(page).locator('.fs-back').click();
  await sheet(page).locator('article.sheet h2', { hasText: 'Gate fix' }).waitFor();
  check(`back in the pop-up ${tag}`, !(await sheet(page).locator('.fs-back').isVisible()), 'Back returns to the item');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.getElementById('fsheet').open);
  check(`escape ${tag}`, await page.evaluate(() => location.hash === '' && document.activeElement && (document.activeElement.getAttribute('data-sheet') || '').startsWith('item=')),
        'Escape closes it, the address is clean, the focus is back on the line');
  await shot(page, tag, '06-closed');

  await d.locator('a.card', { hasText: 'gate-fix' }).first().click();
  await sheet(page).locator('article.sheet h2', { hasText: 'gate-fix' }).waitFor();
  await page.goBack();
  await page.waitForFunction(() => !document.getElementById('fsheet').open);
  check(`browser back ${tag}`, /\/flow$/.test(page.url()), "the browser's Back closes the pop-up and stays on the page");

  await deskHead(page).click();
  await arrows(page, `${tag} desk folded`);
  await deskHead(page).click();
  await page.evaluate(() => window.scrollBy(0, 300));
  await arrows(page, `${tag} scrolled`);
  await page.setViewportSize({ width: width - 53, height });
  await arrows(page, `${tag} resized narrower`);
  await page.setViewportSize({ width, height });
  await arrows(page, `${tag} resized back`);

  await toTop(page, '#history');
  await shot(page, tag, '07-history');
  await targets(page, `${tag} history`);
  for (const [f, name] of [['needs', 'needs'], ['bots', 'bots']]) {
    await page.locator(`#history .hf[data-f="${f}"]`).click();
    await page.waitForSelector('#history .hrow', { state: 'attached', timeout: 5000 }).catch(() => {});  // the first tap fetches them
    await shot(page, tag, `08-history-${name}`);
    const rows = await page.evaluate(() => [...document.querySelectorAll('#history .hrow')].filter(r => r.checkVisibility()).map(r => r.className));
    check(`history filter ${f} ${tag}`, rows.length > 0 && rows.every(c => c.includes(`c-${f}`)), `${rows.length} lines shown`);
  }
  await page.locator('#history .hf[data-f=""]').click();

  await page.locator(`#${DESK_ID} > .dbody > .dlink a`).click();
  await page.waitForURL(/[?&]desk=/);
  await page.waitForSelector('.dhead');
  await shot(page, tag, '09-desk-view', true);
  const closedHistory = await page.locator('#history .hrow').count() === 0 && await page.locator('#history .hload a').count() === 1;
  await page.locator('#history .hload a').click();
  await page.waitForSelector('#history .hrow', { state: 'attached', timeout: 5000 }).catch(() => {});
  check(`desk view history comes on a tap ${tag}`, closedHistory, 'its lines are not on the page until "Show" is tapped');
  check(`desk view ${tag}`, await page.locator('.deskview a.card').count() === 9 &&
        await page.locator('.deskview .queues details.q').count() >= 6 && await page.locator('#history .hrow').count() > 5,
        'its 9 sessions, its lists (the one opened on the overview is still open), its history');
  await arrows(page, `${tag} desk view`, 0);
  await targets(page, `${tag} desk view`);
  await page.locator('.fback a').click();
  await page.waitForURL(u => !/desk=/.test(String(u)));
  await page.waitForSelector('details.desk');
  check(`back to the overview ${tag}`, await desk(page).evaluate(el => el.open) &&
        await queue(page, 'now').evaluate(el => el.open), 'the overview is as it was left: the desk and its list open');
  await shot(page, tag, '10-back');

  await page.evaluate(() => document.querySelectorAll('main details').forEach(x => { x.open = true }));

  await page.waitForFunction(() => !document.querySelector('main details[open] > .qload'), null, { timeout: 10000 }).catch(() => {});
  await arrows(page, `${tag} everything open`, 0);
  await targets(page, `${tag} everything open`);
  check(`no script errors ${tag}`, errors.length === 0, errors.slice(0, 3).join(' | '));
  await context.close();
}

async function reducedMotion(browser) {
  const tag = '393-reduced-motion';
  const context = await browser.newContext({ viewport: { width: 393, height: 852 }, reducedMotion: 'reduce' });
  const page = await context.newPage();
  await refreshWorld(page);
  await page.goto(BASE + '/flow');
  await page.waitForSelector('#flow-arrows g.arrow', { state: 'attached', timeout: 8000 }).catch(() => {});
  const d = desk(page);
  await deskHead(page).click();
  await toTop(page, `#${DESK_ID}`);
  await shot(page, tag, '01-desk-open');
  const still = await page.evaluate(() => {
    const css = (sel, prop) => { const x = document.querySelector(sel); return x ? getComputedStyle(x)[prop] : null; };
    return { dot: css('.s-working .dot', 'animationName'), arrow: css('#flow-arrows g.arrow', 'transitionDuration'),
             line: css('#flow-arrows g.arrow .line', 'animationName'), dots: document.querySelectorAll('#flow-arrows .dotm').length };
  });
  check('reduced motion: nothing moves', still.dot === 'none' && (still.arrow === null || parseFloat(still.arrow) === 0) &&
        (still.line === null || still.line === 'none') && still.dots === 0, JSON.stringify(still));
  await d.locator('a.card').first().click();
  await sheet(page).locator('article.sheet h2').waitFor();
  const dialog = await sheet(page).evaluate(el => { const s = getComputedStyle(el); return { animation: s.animationName, transition: parseFloat(s.transitionDuration) }; });
  check('reduced motion: the dialog opens without animation', dialog.animation === 'none' && dialog.transition === 0, JSON.stringify(dialog));
  await shot(page, tag, '02-session');
  await context.close();
}

async function noScript(browser) {
  const tag = '393-no-script';
  const context = await browser.newContext({ viewport: { width: 393, height: 852 }, javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(BASE + '/flow');
  await deskHead(page).click();
  await queue(page, 'now').locator('summary').click();

  await queue(page, 'now').locator('.qload a').click();
  await page.waitForURL(/[?&]q=now/);
  check('no script: a list opens on its desk\'s view', await page.locator('details.q[open] a.row').count() === 3, page.url());
  await page.locator('details.q[open] a.row').first().click();
  await page.waitForURL(/[?&]item=/);
  await shot(page, tag, '01-item-page', true, false);
  check('no script: an item opens as a page', await page.locator('.sheetpage article.sheet h2').count() === 1, page.url());
  await page.locator('.fback a').click();
  await page.waitForURL(/[?&]desk=/);
  check('no script: its back link leads to the desk', await page.locator('.dhead h2', { hasText: DESK }).count() === 1, page.url());
  await page.goto(BASE + '/flow?h=needs#history');
  const rows = await page.locator('#history .hrow:visible').evaluateAll(xs => xs.map(x => x.className));
  check('no script: the history filter is a link', rows.length > 0 && rows.every(c => c.includes('c-needs')), `${rows.length} lines shown`);
  await shot(page, tag, '02-history-needs', false, false);
  await context.close();
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const [w, h] of [[393, 852], [1440, 900]]) {
      for (const scheme of ['light', 'dark']) await walk(browser, w, h, scheme);
    }
    await reducedMotion(browser);
    await noScript(browser);
  } catch (e) {
    check('the run finished', false, String(e && e.stack || e).slice(0, 600));
  } finally {
    await browser.close();
  }
  const failed = results.filter(r => !r.ok);
  console.log(`\n${results.length - failed.length} of ${results.length} checks passed; screenshots in ${OUT}`);
  process.exit(failed.length ? 1 : 0);
})();
