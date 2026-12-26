import { expect, test } from '@playwright/test';

const snapshots = [{
  snapshot_id: 'fixture-snapshot-2026-12-15T12-00-00-very-long-id',
  created_at: '2026-12-15T12:00:00Z',
  sha256: 'demo',
}];

const screens = [
  ['publishing', 'settings-publishing', 'publishing-public-url'],
  ['providers', 'settings-providers', 'provider-slot-llm'],
  ['dispatch', 'settings-dispatch', 'turn-timeout'],
  ['models', 'settings-models', 'model-pull'],
  ['users', 'settings-users', 'user-fixture-admin'],
  ['backup', 'settings-backup', 'backup-restore-button'],
] as const;

for (const [tab, panel, control] of screens) {
  test(`MC settings ${tab}: deep link, themed density and original control`, async ({ page }, testInfo) => {
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    let writeRequests = 0;
    await page.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname;
      if (route.request().method() !== 'GET') {
        writeRequests++;
        return route.fulfill({ status: 501, json: { detail: 'write not part of this fixture' } });
      }
      if (path.endsWith('/session')) {
        return route.fulfill({ json: { authenticated: true, user: 'fixture',
          role: 'admin', brands: ['fixture-brand'] } });
      }
      if (path.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
      if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (path.endsWith('/modules/navigation')) return route.fulfill({ json: { items: [] } });
      if (path.endsWith('/settings/publishing')) return route.fulfill({ json: { public_url: 'https://fixture.invalid' } });
      if (path.endsWith('/settings/providers')) return route.fulfill({ json: { matrix: {
        llm: { backend: 'ollama', options: ['ollama', 'other'], configured: true },
      } } });
      if (path.endsWith('/settings/dispatch')) return route.fulfill({ json: {
        worker_turn_timeout_seconds: 45, require_self_test: true, allow_core_execution: false, capability_nodes: {},
      } });
      if (path.endsWith('/system/models/catalog')) return route.fulfill({ json: { models: [] } });
      if (path.endsWith('/system/models/nodes')) return route.fulfill({ json: { nodes: [] } });
      if (path.endsWith('/settings/users')) return route.fulfill({ json: { users: [
        { user: 'fixture-admin', role: 'admin', brands: null, display_name: '', email: '', editable: false },
      ] } });
      if (path.endsWith('/system/backups')) return route.fulfill({ json: { snapshots } });
      return route.fulfill({ json: [] });
    });

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.addInitScript(() => {
      if (!sessionStorage.getItem('settings-theme-initialized')) {
        localStorage.setItem('vertep_mc_theme', 'void');
        sessionStorage.setItem('settings-theme-initialized', '1');
      }
    });
    await page.goto(`/mc/settings?tab=${tab}`);
    const section = page.getByTestId(panel);
    await expect(section).toBeVisible();
    await expect(page.getByTestId(control)).toBeVisible();
    await expect(section.locator('..')).toHaveAttribute('data-settings-layout', 'mc');
    if (tab === 'publishing') {
      await expect(page.getByTestId(control)).toHaveValue('https://fixture.invalid');
    } else if (tab === 'providers') {
      await expect(page.getByTestId('provider-select-llm')).toHaveValue('ollama');
      await expect(page.getByTestId('provider-switch-llm')).toBeDisabled();
    } else if (tab === 'dispatch') {
      await expect(page.getByTestId('dispatch-require-self-test')).toBeChecked();
      await expect(page.locator('#dispatch-turn-timeout')).toHaveValue('45');
    } else if (tab === 'models') {
      await expect(page.getByTestId('pull-model-button')).toBeDisabled();
    } else if (tab === 'users') {
      await expect(page.getByTestId(control).getByRole('button')).toHaveCount(0);
    } else {
      await page.getByTestId(control).click();
      await expect(page.getByText('Відновити резервну копію', { exact: true })).toBeVisible();
      await page.getByRole('dialog').getByRole('button', { name: 'Скасувати', exact: true }).click();
    }
    await page.screenshot({ path: testInfo.outputPath(`${tab}-void-1280.png`) });
    await page.setViewportSize({ width: 390, height: 850 });
    await page.getByTestId('mc-theme-toggle').click();
    await page.getByTestId('mc-theme-light').click();
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
    await expect(page.getByTestId(control)).toBeVisible();
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391);
    await page.screenshot({ path: testInfo.outputPath(`${tab}-light-390.png`) });
    expect(writeRequests).toBe(0);
  });
}

test('MC Settings deep link remains inaccessible to a moderator', async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  let privilegedReads = 0;
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: {
      authenticated: true, user: 'fixture-moderator', role: 'moderator', brands: ['fixture-brand'],
    } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
    if (path.endsWith('/modules/navigation')) return route.fulfill({ json: { items: [] } });
    if (path.endsWith('/settings/users')) privilegedReads++;
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/settings?tab=users');
  await expect(page).not.toHaveURL(/\/mc\/settings/);
  await expect(page.getByTestId('settings-users')).toHaveCount(0);
  expect(privilegedReads).toBe(0);
});
