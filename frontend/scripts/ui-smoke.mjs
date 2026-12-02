// Drive the built dashboard through a browser and fail on console errors.
//
// Needs a server that already has a project and one run:
//   SMOKE_BASE=http://127.0.0.1:8099 SMOKE_EMAIL=... SMOKE_PASSWORD=... \
//   SMOKE_PROJECT=posttrain bun scripts/ui-smoke.mjs
//
// SMOKE_BROWSER points at a Chromium build; it defaults to Microsoft Edge on
// macOS because that is what this machine has. Screenshots land in SMOKE_OUT.
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

const base = process.env.SMOKE_BASE || 'http://127.0.0.1:8099';
const email = process.env.SMOKE_EMAIL;
const password = process.env.SMOKE_PASSWORD;
const project = process.env.SMOKE_PROJECT || 'posttrain';
const run = process.env.SMOKE_RUN || '';
const out = resolve(process.env.SMOKE_OUT || '../build/debug');
const executablePath =
	process.env.SMOKE_BROWSER ||
	'/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge';

if (!email || !password) {
	console.error('set SMOKE_EMAIL and SMOKE_PASSWORD');
	process.exit(2);
}
mkdirSync(out, { recursive: true });

const browser = await chromium.launch({ executablePath, headless: true });
const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
const problems = [];
page.on('pageerror', (e) => problems.push('pageerror: ' + e.message));
page.on('console', (m) => {
	if (m.type() === 'error') problems.push('console: ' + m.text());
});

const shot = (name) => page.screenshot({ path: join(out, name) });

await page.goto(base + '/login', { waitUntil: 'networkidle' });
await page.fill('#email', email);
await page.fill('#password', password);
await page.click('button:has-text("Sign in")');
await page.waitForURL(base + '/', { timeout: 8000 }).catch(() => {});
await page.waitForTimeout(1200);
await shot('01-projects.png');

// The project wizard is server-driven: adapters and presets come from the API.
await page.click('button:has-text("New project")');
await page.waitForTimeout(300);
await shot('12-wizard-basics.png');
await page.fill('#pname', 'Smoke Project');
await page.fill('#pslug', 'smoke-project');
await page.click('button:has-text("Continue")');
await page.waitForTimeout(300);
await page.fill('#datadir', '/tmp/runs');
await page.click('button:has-text("Continue")');
await page.waitForTimeout(300);
await page.selectOption('#adapter', 'slurm');
await page.waitForTimeout(300);
await shot('13-wizard-slurm.png');
const slurmFields = await page.locator('input[id^="exec-"]').count();
await page.keyboard.press('Escape');
await page.waitForTimeout(300);

await page.goto(`${base}/p/${project}${run ? `?run=${run}` : ''}`, { waitUntil: 'networkidle' });
await page.waitForTimeout(1500);
await page.screenshot({ path: join(out, '02-dashboard.png'), fullPage: true });
const canvases = await page.locator('canvas').count();
const images = await page.locator('img[src*="/api/v1/media/"]').count();

await page.goto(`${base}/p/${project}/runs`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await shot('03-runs.png');

const runHref = await page.locator('tbody a').first().getAttribute('href');
if (runHref) {
	await page.goto(base + runHref, { waitUntil: 'networkidle' });
	await page.waitForTimeout(1500);
	await shot('04-run.png');
}

await page.goto(`${base}/p/${project}/board`, { waitUntil: 'networkidle' });
await page.waitForTimeout(800);
await page.click('button:has-text("New task")');
await page.waitForTimeout(300);
await page.fill('#ttitle', 'Smoke task');
await page.getByRole('button', { name: 'Save', exact: true }).last().click();
await page.waitForTimeout(800);
await page.screenshot({ path: join(out, '14-board.png'), fullPage: true });
const boardCards = await page.locator('section[role="list"] div[draggable="true"]').count();

await page.goto(`${base}/p/${project}/flows`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await page.click('a[href*="/flows/"]');
await page.waitForTimeout(1800);
await shot('05-flow.png');
const nodes = await page.locator('.svelte-flow__node').count();

await page.goto(`${base}/wall/${project}`, { waitUntil: 'networkidle' });
await page.waitForTimeout(1200);
await shot('06-wall.png');

await page.goto(`${base}/p/${project}/settings`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await page.screenshot({ path: join(out, '07-settings.png'), fullPage: true });

await page.goto(`${base}/settings`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await page.screenshot({ path: join(out, '08-settings-account.png'), fullPage: true });

await page.goto(`${base}/settings/tokens`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await page.screenshot({ path: join(out, '09-settings-tokens.png'), fullPage: true });
const settingsNav = await page.locator('nav[aria-label="Settings sections"] a').count();

await page.goto(`${base}/settings/admin`, { waitUntil: 'networkidle' });
await page.waitForTimeout(600);
await page.screenshot({ path: join(out, '10-settings-admin.png'), fullPage: true });
const adapterUpload = await page.locator('#adapter-file').count();
const alertForm = await page.locator('#achan-type, #achan-name').count();
const smtpFields = await page.locator('#smtp-host, #smtp-port, #smtp-sender').count();
const sshKey = (await page.locator('pre').first().textContent())?.trim() ?? '';
const sshKeyOk = sshKey.startsWith('ssh-ed25519 ');

// Renaming the lab must reach the sidebar without a reload, then be put back.
const labInput = page.locator('input[id^="lab-"]').first();
const labBefore = await labInput.inputValue();
await labInput.fill('Smoke Lab');
await page.getByRole('button', { name: 'Save', exact: true }).click();
await page.waitForTimeout(800);
const labAfter = (
	await page.locator('a[href="/"] span.font-semibold').first().textContent()
)?.trim();
await labInput.fill(labBefore);
await page.getByRole('button', { name: 'Save', exact: true }).click();
await page.waitForTimeout(400);
const labRenameOk = labAfter === 'Smoke Lab';

await page.goto(`${base}/register`, { waitUntil: 'networkidle' });
await page.waitForTimeout(400);
await shot('11-register.png');

await browser.close();
console.log(
	JSON.stringify(
		{ screenshots: out, canvases, images, nodes, settingsNav, labRenameOk, slurmFields,
			boardCards, adapterUpload, alertForm, smtpFields, sshKeyOk, problems },
		null,
		2
	)
);
process.exit(problems.length ? 1 : 0);