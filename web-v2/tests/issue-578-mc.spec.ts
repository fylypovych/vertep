import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'reader', role: 'moderator', brands: ['brand01'] } });
    }
    if (path.endsWith('/status')) {
      return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    }
    if (path.endsWith('/setup')) {
      return route.fulfill({ json: { configured: false, roles: {}, hardware: {} } });
    }
    if (path.endsWith('/modules/navigation')) {
      return route.fulfill({ json: { items: [
        { path: '/modules/reader-module', label: 'Reader module', admin_only: false },
        { path: '/modules/storyboard', label: 'Сторіборд', admin_only: false },
        { path: '/modules/admin-module', label: 'Admin module', admin_only: true },
      ] } });
    }
    return route.fulfill({ json: [] });
  });
});

for (const width of [1280, 390]) {
  test(`MC tokens render at ${width}px and stay inside the shell`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/mc/jobs');

    const shell = page.locator('.mc-shell');
    await expect(shell).toHaveCSS('background-color', 'rgb(7, 10, 13)');
    await shell.getByTestId('mc-theme-toggle').click();
    await expect(shell.getByRole('menuitemradio')).toHaveCount(11);
    await shell.getByTestId('mc-theme-light').click();
    await expect(shell).toHaveCSS('background-color', 'rgb(255, 255, 255)');

    if (width === 390) {
      await page.getByTestId('mc-mobile-menu-toggle').click();
    }
    await expect(shell.getByRole('link', { name: 'Reader module' })).toBeVisible();
    await expect(shell.getByRole('link', { name: 'Admin module' })).toHaveCount(0);
    await shell.locator('nav a[href="/mc/modules"]').click();
    await expect(page).toHaveURL(/\/mc\/modules$/);
    await expect(shell.locator('nav a[href="/mc/settings"]')).toHaveCount(0);

    // The old v2/v3 interfaces are in the theme menu under «Старі».
    await shell.getByTestId('mc-theme-toggle').click();
    await expect(shell.getByTestId('switch-to-v3')).toBeVisible();
    await shell.getByTestId('switch-to-v2').click();
    await expect(shell).toHaveCount(0);
    await expect(page.locator('html')).not.toHaveClass(/\b(void|light|mc-dark)\b/);
  });
}

for (const [path, selector] of [['/login', 'app-login'], ['/setup?token=abc', 'app-setup']]) {
  test(`${path} uses the saved MC palette`, async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_mc_theme', 'paper');
    });
    await page.route('**/api/**/session', route => route.fulfill({ json: { authenticated: false } }));
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await expect(page.locator(selector)).toHaveClass(/\bmc-public\b/);
    await expect(page.locator(selector)).toHaveCSS('background-color', 'rgb(247, 244, 237)');
  });
}

test('the legacy MC storyboard link opens the module host', async ({ page }) => {
  await page.route('**/api/modules/ui-extensions', route => route.fulfill({ json: { extensions: [
    { module_id: 'storyboard', url: '/api/modules/ui/storyboard/index.html' },
  ] } }));
  await page.route('**/api/modules/ui/storyboard/index.html', route => route.fulfill({
    contentType: 'text/html',
    headers: {
      'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'",
    },
    body: readFileSync('../modules/storyboard/ui/index.html', 'utf8'),
  }));
  await page.goto('/mc/storyboard');
  await expect(page).toHaveURL(/\/mc\/modules\/storyboard$/);
  await expect(page.getByTestId('module-extension')).toBeVisible();
  const storyboard = page.frameLocator('[data-testid="module-extension-frame"]');
  await expect(storyboard.getByRole('heading', { name: 'Бібліотека сценаріїв' })).toBeVisible();
  await expect(storyboard.locator('body')).toHaveCSS('background-color', 'rgb(7, 10, 13)');
  await page.locator('.mc-shell [data-testid="mc-theme-toggle"]').click();
  await page.getByTestId('mc-theme-light').click();
  await expect(storyboard.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
});

const panelPages = [
  '', '/jobs', '/queue', '/workers', '/workflows', '/modules', '/logs', '/health', '/profile',
  '/characters', '/brands', '/published', '/settings', '/lab', '/modules/storyboard',
];

for (const width of [1280, 390]) {
  for (const theme of ['void', 'light']) {
    test(`MC pages stay within ${width}px in ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript(value => localStorage.setItem('vertep_mc_theme', value), theme);
      await page.route('**/api/**/session', route => route.fulfill({
        json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
      }));
      await page.route('**/api/modules/navigation', route => route.fulfill({ json: { items: [
        { path: '/characters', label: 'Персонажі' },
        { path: '/brands', label: 'Бренди' },
        { path: '/published', label: 'Опубліковано' },
      ] } }));
      for (const path of panelPages) {
        await page.goto('/mc' + path, { waitUntil: 'domcontentloaded' });
        await expect(page.locator('.mc-shell main')).toBeVisible();
        await expect(page).toHaveURL(url => url.pathname === '/mc' + path);
        await expect.poll(() => page.locator('html').evaluate(root => root.scrollWidth)).toBeLessThanOrEqual(width);
      }
    });
  }
}

test('MC sidebar «Налаштування» group lists the settings sections', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('**/api/**/session', route => route.fulfill({
    json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
  }));
  await page.route('**/api/system/backups/available', route => route.fulfill({
    json: { available: false },
  }));
  await page.goto('/mc/settings?tab=general');
  const menu = page.getByRole('navigation', { name: 'Навігація' });
  await expect(menu.locator('a[href^="/mc/settings?tab="]')).toHaveCount(7);
  await expect(menu.getByRole('link', { name: 'Загальне' })).toHaveAttribute('aria-current', 'page');
  const pipeline = menu.getByRole('link', { name: 'Конвеєр і провайдери' });
  await pipeline.click();
  await expect(page).toHaveURL(/\/mc\/settings\?tab=pipeline$/);
  await expect(pipeline).toHaveAttribute('aria-current', 'page');
  await expect(menu.getByRole('link', { name: 'Загальне' })).not.toHaveAttribute('aria-current', 'page');
  await expect(page.locator('.mc-settings-nav')).toHaveCount(0);
});

test('MC desktop sidebar collapses to the same accessible sections', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/mc/jobs');
  const menu = page.getByRole('navigation', { name: 'Навігація' });
  await expect(menu.getByRole('link', { name: 'Завдання' })).toHaveAttribute('aria-current', 'page');
  const rail = page.locator('.mc-nav-rail');
  await expect(rail).toHaveCSS('width', '220px');
  await page.getByRole('button', { name: 'Згорнути меню' }).click();
  await expect(rail).toHaveCSS('width', '56px');
  await menu.getByRole('link', { name: 'Модулі' }).click();
  await expect(page).toHaveURL(/\/mc\/modules$/);
  await page.getByRole('button', { name: 'Розгорнути меню' }).click();
  await expect(rail).toHaveCSS('width', '220px');
});

test('MC shows the worker confirmation dialog without issuing a request when cancelled', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  let revokeCalls = 0;
  await page.route('**/api/**/session', route => route.fulfill({
    json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
  }));
  await page.route('**/api/workers', route => route.fulfill({
    json: [{ node_id: 'node-test', node_name: 'Test node', role: 'worker', status: 'READY', capabilities: [] }],
  }));
  await page.route('**/api/nodes/node-test/revoke', route => {
    if (route.request().method() === 'POST') revokeCalls++;
    return route.fulfill({ json: {} });
  });
  await page.goto('/mc/workers');
  const table = page.getByTestId('workers-table');
  await expect(table.getByRole('row').last()).toHaveCSS('display', 'grid');
  const remove = table.getByRole('button', { name: 'Видалити' });
  await expect(remove).toBeInViewport();
  await remove.click();
  const confirm = page.getByRole('dialog', { name: 'Видалити вузол' });
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', { name: 'Скасувати' }).press('Escape');
  await expect(confirm).toHaveCount(0);
  expect(revokeCalls).toBe(0);
});

test('MC shares the existing sign-out flow', async ({ page }) => {
  let authenticated = true;
  await page.route('**/api/**/session', route => {
    if (route.request().method() === 'DELETE') authenticated = false;
    return route.fulfill({ json: authenticated
      ? { authenticated, user: 'user', role: 'moderator' }
      : { authenticated } });
  });
  await page.goto('/mc');
  await page.getByRole('button', { name: 'Вийти' }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(authenticated).toBe(false);
});

test('MC keeps job actions in the mobile card viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  await page.route('**/api/jobs?*', route => route.fulfill({ json: {
    items: [{ job_id: 'mobile-job', topic: 'Mobile test job', status: 'READY', created_at: '2026-12-09T12:00:00Z' }],
    total: 1, page: 1, per_page: 10, pages: 1, has_more: false,
  } }));
  await page.goto('/mc/jobs');
  const row = page.getByTestId('jobs-table').getByRole('row', { name: /Mobile test job/ });
  await expect(row).toHaveCSS('display', 'grid');
  await expect(row.getByRole('button', { name: 'Відкрити' })).toBeInViewport();
});
