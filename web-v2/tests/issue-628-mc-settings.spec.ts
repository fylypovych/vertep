import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';

const sections = {
  backup: 'backup', providers: 'providers', dispatch: 'dispatch', bindings: 'dispatch', 'request-limit': 'request-limit', branding: 'branding', 'workflow-mode': 'workflow-mode', share: 'share',
  telegram: 'telegram', secrets: 'secrets', security: 'security', certificates: 'security',
  'video-engine': 'video-engine', 'self-test': 'maintenance', cleanup: 'maintenance', restart: 'maintenance',
  'module-archives': 'maintenance', update: 'update', 'rolling-update': 'update',
} as const;

const settingsFixtures: Record<string, unknown> = {
  '/api/setup': { configured: true },
  '/api/system/backups': { snapshots: [{ snapshot_id: '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef', created_at: '2026-12-19T13:00:00Z' }] },
  '/api/status': { system: { state: 'NORMAL' } },
  '/api/modules/navigation': { items: [] },
  '/api/settings/providers': { matrix: {
    llm: { backend: 'ollama', options: ['ollama', 'openai'], configured: true },
    stt: { backend: 'faster-whisper', options: ['faster-whisper'], configured: false },
  } },
  '/api/settings/dispatch': { worker_turn_timeout_seconds: 73, require_self_test: true, allow_core_worker_execution: false, capability_nodes: { image_generation: ['fixture-node'] } },
  '/api/settings/request-limit': { max_request_mb: 64, min_mb: 1, max_mb: 128, max_file_mb: 40, max_knowledge_mb: 30 },
  '/api/settings/workflow-mode': { mode: 'static', dynamic_available: true, active_dynamic_jobs: 0 },
  '/api/settings/share': { enabled: false, share: 'vertep_share', users: [] },
  '/api/telegram/status': { configured: false },
  '/api/settings/secrets': { secrets: {} },
  '/api/settings/video-engine': {
    selected: 'native', effective: 'native', ready: true, reason: '', options: [], providers: {},
    settings: {}, native: {}, moneyprinter: {},
  },
  '/api/nodes/module-registry/updates': { plans: [] },
  '/api/nodes/module-registry/lifecycle': { modules: [] },
  '/api/nodes/module-catalog': { modules: [] },
};

for (const width of [1280, 390]) for (const theme of ['void', 'light']) {
  test(`dedicated MC settings forms · ${theme} ${width}px`, async ({ page }, testInfo) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width, height: 900 });
    await page.addInitScript(activeTheme => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_mc_theme', activeTheme);
    }, theme);
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    const errors: string[] = [];
    const writes: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error' && message.text().includes('[GlobalErrorHandler]')) errors.push(message.text());
    });
    await page.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname;
      if (!['GET', 'HEAD'].includes(route.request().method())) {
        writes.push(path);
        return route.fulfill({ status: 501, json: { detail: 'write not part of this fixture' } });
      }
      if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin', brands: [] } });
      if (path.endsWith('/logo')) return route.fulfill({ status: 404 });
      return route.fulfill({ json: settingsFixtures[path] ?? [] });
    });
    for (const [tab, view] of Object.entries(sections)) {
      await page.goto(`/mc/settings?tab=${tab}`);
      await expect(page).toHaveURL(new RegExp(`/mc/settings[?]tab=${tab}$`));
      await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
      const section = page.locator(`app-mc-settings-${view}`).getByTestId(`settings-${view}`);
      await expect(section).toBeVisible();
      await expect(page.locator(`app-settings-${view}`)).toHaveCount(0);
      if (tab === 'backup') {
        await expect(section.getByTestId('backup-create-button')).toBeVisible();
        await expect(section.getByTestId('backup-download-link')).toHaveAttribute('href', /\/api\/system\/backups\/[a-f0-9]+\/download$/);
        await expect(section.getByTestId('backup-restore-button')).toBeVisible();
        await expect.poll(() => section.evaluate(el => {
          const styles = getComputedStyle(el);
          const probe = document.createElement('span');
          probe.style.backgroundColor = 'hsl(var(--card))';
          el.append(probe);
          const background = getComputedStyle(probe).backgroundColor;
          probe.remove();
          return styles.backgroundColor === background;
        })).toBe(true);
      }
      if (tab === 'providers') {
        await expect(section.getByTestId('provider-select-llm')).toHaveValue('ollama');
        await expect(section.getByTestId('provider-switch-llm')).toBeDisabled();
        await expect(section.getByTestId('providers-worker-link-stt')).toHaveAttribute('href', '/mc/workers');
      }
      if (tab === 'dispatch') {
        await expect(section.getByTestId('turn-timeout').locator('input')).toHaveValue('73');
        await expect(section.getByTestId('dispatch-require-self-test')).toBeChecked();
        await expect(section.getByTestId('dispatch-allow-core')).not.toBeChecked();
        await expect(section.getByTestId('dispatch-capability-nodes')).toHaveCount(0);
      }
      if (tab === 'bindings') {
        await expect(section.getByTestId('dispatch-binding-image_generation')).toContainText('fixture-node');
        await expect(section.getByTestId('turn-timeout')).toHaveCount(0);
      }
      if (tab === 'request-limit') {
        await expect(section.getByTestId('request-limit-mb')).toHaveValue('64');
        await expect(section.getByTestId('file-limit-mb')).toHaveValue('40');
        await expect(section.getByTestId('knowledge-limit-mb')).toHaveValue('30');
      }
      if (tab === 'workflow-mode') await expect(section.getByTestId('workflow-mode-select')).toHaveValue('static');
      if (tab === 'telegram') await expect(section.getByTestId('telegram-access-save')).toBeDisabled();
      if (tab === 'secrets') await expect(section.getByTestId('secrets-publishing-moved')).toHaveCount(0);
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`${tab}-${theme}-${width}.png`), animations: 'disabled' });
    }
    expect(errors).toEqual([]);
    expect(writes).toEqual([]);
  });
}

test('canonical MC auth routes expose the palette on the root without changing guest routes', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('vertep_ui_version', 'mc');
    localStorage.setItem('vertep_mc_theme', 'light');
  });
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path === '/api/setup'
      ? { configured: false, roles: {}, hardware: {} }
      : { authenticated: false } });
  });
  await page.goto('/login');
  await expect(page.getByTestId('login-username')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await page.goto('/setup');
  await expect(page.locator('app-setup h1')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
  await expect(page.locator('app-mc-nav-rail')).toHaveCount(0);
  await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', 'mc');
});

test('Character Engine extension relays status and the module-wide mode and follows both MC themes', async ({ page }) => {
  const url = '/api/modules/ui/character_engine/index.html';
  await page.addInitScript(() => localStorage.setItem('vertep_mc_theme', 'void'));
  const writes: unknown[] = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin', brands: [] } });
    if (path === url) return route.fulfill({ contentType: 'text/html',
      headers: { 'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'self'" },
      body: readFileSync('../modules/character_engine/extension/index.html', 'utf8') });
    if (path === '/api/modules/ui-extensions') return route.fulfill({ json: { extensions: [
      { module_id: 'character_engine', url, api_base: '/api/modules/character_engine/v1' },
    ] } });
    if (path === '/api/modules/character_engine/v1/status') return route.fulfill({ json: { mode: 'application', status: 'available' } });
    if (path === '/api/modules/character_engine/v1/mode') {
      if (route.request().method() === 'GET') return route.fulfill({ json: { mode: 'simple', epoch: 1 } });
      writes.push(route.request().postDataJSON());
      return route.fulfill({ json: { mode: 'advanced', epoch: 2 } });
    }
    return route.fulfill({ json: settingsFixtures[path] ?? [] });
  });
  await page.goto('/mc/modules/character_engine');
  const frame = page.getByTestId('module-extension-frame');
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(frame).toHaveAttribute('referrerpolicy', 'no-referrer');
  const root = frame.contentFrame().locator('html');
  const body = frame.contentFrame().locator('body');
  await expect(root).toHaveAttribute('data-mc-theme', '');
  await expect(root).toHaveCSS('color-scheme', 'dark');
  await expect(body.locator('#status')).toContainText('Рушій працює');
  await expect(body.getByRole('button', { name: 'Оновити' })).toHaveCount(0);
  const advanced = body.getByRole('radio', { name: /Розширений/ });
  await expect(body.getByRole('radio', { name: /Простий/ })).toBeChecked();
  await advanced.check();
  await body.getByRole('button', { name: 'Зберегти режим' }).click();
  await expect(body.locator('#mode-message')).toContainText('Режим збережено');
  await expect(advanced).toBeChecked();
  expect(writes).toEqual([{ mode: 'advanced', expected_epoch: 1 }]);
  await page.getByTestId('mc-theme-toggle').click();
  await page.getByTestId('mc-theme-light').click();
  await expect(root).toHaveCSS('color-scheme', 'light');
  await expect(body).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await page.getByTestId('mc-theme-toggle').click();
  await page.getByTestId('mc-layout-glass').click();
  await expect(root).toHaveAttribute('data-mc-layout', 'glass');
  await expect(body).not.toHaveCSS('background-image', 'none');
  await expect(advanced).toBeChecked();
  expect(writes).toEqual([{ mode: 'advanced', expected_epoch: 1 }]);
});
