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
    const themes = shell.locator('header select');
    await expect(themes.locator('option')).toHaveCount(11);
    await themes.selectOption('light');
    await expect(shell).toHaveCSS('background-color', 'rgb(255, 255, 255)');

    if (width === 390) {
      await page.getByTestId('mc-mobile-menu-toggle').click();
    }
    await expect(shell.getByRole('link', { name: 'Reader module' })).toBeVisible();
    await expect(shell.getByRole('link', { name: 'Admin module' })).toHaveCount(0);
    await shell.locator('nav a[href="/mc/modules"]').click();
    await expect(page).toHaveURL(/\/mc\/modules$/);
    await expect(shell.locator('nav a[href="/mc/settings"]')).toHaveCount(0);

    if (width === 390) {
      await page.getByTestId('mc-mobile-menu-toggle').click();
    }
    await page.getByTestId('switch-to-v2').click();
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
  await page.locator('.mc-shell header select').selectOption('light');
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
