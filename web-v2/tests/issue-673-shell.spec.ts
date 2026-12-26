import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'moderator', brands: ['brand01'] } });
    }
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: {
      items: [
        { path: '/modules/reader-module', label: 'Reader module', admin_only: false },
        { path: '/modules/admin-module', label: 'Admin module', admin_only: true },
      ],
    } });
    return route.fulfill({ json: [] });
  });
});

for (const width of [1280, 390]) {
  test(`one shared responsive shell and authorized navigation at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/mc/jobs');
    const shell = page.locator('.mc-shell');
    await expect(shell).toHaveCount(1);
    await expect(shell.locator('main > router-outlet')).toHaveCount(1);
    // Mark the live root: a palette/layout switch must not remount the shell or
    // change its URL. The approved visual combinations share the same router.
    await shell.evaluate(el => el.setAttribute('data-shell-probe', 'same-instance'));
    for (const [layout, theme] of [['glass', 'light'], ['glass', 'void'], ['mc', 'light'], ['mc', 'void']]) {
      await shell.getByTestId('mc-theme-toggle').click();
      await shell.getByTestId('mc-layout-' + layout).click();
      await expect(shell.getByTestId('mc-theme-toggle')).toHaveAttribute('aria-expanded', 'false');
      await shell.getByTestId('mc-theme-toggle').click();
      await shell.getByTestId('mc-theme-' + theme).click();
      await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', layout);
      await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
      await expect(shell).toHaveAttribute('data-shell-probe', 'same-instance');
      await expect(page).toHaveURL(/\/mc\/jobs$/);
      await expect(shell.locator('main > router-outlet')).toHaveCount(1);
      await expect.poll(() => page.locator('html').evaluate(root => root.scrollWidth)).toBeLessThanOrEqual(width);
    }

    const mobileMenu = page.getByTestId('mc-mobile-menu-toggle');
    const rail = shell.locator('.mc-nav-rail');
    const nav = rail.locator('#mc-navigation');
    if (width === 390) {
      await mobileMenu.click();
      const close = rail.getByRole('button', { name: 'Закрити меню' });
      await expect(close).toBeFocused();
      await expect(rail).toHaveAttribute('aria-modal', 'true');
      await expect(shell.locator('.mc-frame')).toHaveAttribute('inert', '');
      await close.press('Escape');
      await expect(rail).not.toBeVisible();
      await expect(mobileMenu).toBeFocused();
      await mobileMenu.click();
    } else {
      await expect(rail).toHaveCSS('width', '220px');
      // Compact mode remains accessible and expanding a nested area exposes its
      // actual child links rather than navigating implicitly.
      await rail.getByRole('button', { name: 'Згорнути меню' }).click();
      await expect(rail).toHaveCSS('width', '56px');
      await nav.getByRole('button', { name: 'Медіатека' }).click();
      await expect(rail).toHaveCSS('width', '220px');
    }
    await expect(nav.getByRole('link', { name: 'Reader module' })).toBeVisible();
    await expect(nav.getByRole('link', { name: 'Admin module' })).toHaveCount(0);
    await expect(nav.locator('a[href^="/mc/settings"]')).toHaveCount(0);
    await expect(nav.getByRole('link', { name: 'Алерти' })).toHaveAttribute('href', '/mc/alerts');
    const mediaButton = nav.getByRole('button', { name: 'Медіатека' });
    if (await mediaButton.getAttribute('aria-expanded') === 'false') await mediaButton.click();
    await expect(nav.getByRole('link', { name: 'Файловий менеджер' })).toHaveAttribute('href', '/mc/files?view=files');
    await expect(nav.getByRole('link', { name: 'Галерея' })).toHaveAttribute('href', '/mc/files?view=gallery');
    await expect(nav.getByRole('link', { name: 'Бібліотека' })).toHaveAttribute('href', '/mc/files?view=library');
    await expect(nav.getByRole('link', { name: 'Знання' })).toHaveAttribute('href', '/mc/files?view=knowledge');
    await nav.getByRole('link', { name: 'Галерея' }).click();
    await expect(page).toHaveURL(/\/mc\/files\?view=gallery$/);
    if (width === 390) await mobileMenu.click();
    await expect(nav.getByRole('link', { name: 'Галерея' })).toHaveAttribute('aria-current', 'page');
    await expect(nav.getByRole('link', { name: 'Файловий менеджер' })).not.toHaveAttribute('aria-current', 'page');
    await expect(nav.getByRole('link', { name: 'Бібліотека' })).not.toHaveAttribute('aria-current', 'page');
    await expect(nav.getByRole('link', { name: 'Знання' })).not.toHaveAttribute('aria-current', 'page');
    await expect.poll(() => page.locator('html').evaluate(root => root.scrollWidth)).toBeLessThanOrEqual(width);
  });
}


test('legacy live system reason and account actions remain available through the canonical shell', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  let mode = 'READ_ONLY';
  let reason = 'Service protection';
  let authenticated = true;
  let logoutCalls = 0;
  await page.clock.install();
  await page.route('**/api/status', route => route.fulfill({ json: { system: { state: mode, reason } } }));
  await page.route('**/api/session', route => {
    if (route.request().method() === 'DELETE') {
      authenticated = false;
      logoutCalls++;
    }
    return route.fulfill({ json: authenticated
      ? { authenticated, user: 'fixture', display_name: 'Verified User', role: 'admin', brands: null }
      : { authenticated } });
  });
  await page.goto('/mc/jobs');
  const status = page.getByTestId('header-system-state');
  await expect(status).toContainText('Тільки читання');
  await expect(status).toContainText(reason);
  mode = 'EMERGENCY';
  reason = 'Restore in progress';
  await page.clock.fastForward(31_000);
  await expect(status).toContainText('Аварія');
  await expect(status).toContainText(reason);

  const profile = page.getByRole('button', { name: 'Меню користувача' });
  await profile.click();
  const menu = page.locator('#mc-profile-menu');
  await expect(menu).toContainText('Verified User');
  await expect(menu.getByRole('link', { name: 'Змінити пароль' })).toHaveAttribute('href', '/mc/profile#password');
  await expect(menu.getByRole('link', { name: 'Профіль' })).toBeFocused();
  await menu.getByRole('link', { name: 'Профіль' }).press('Escape');
  await expect(profile).toBeFocused();
  await profile.click();
  await expect(menu).toBeVisible();
  await expect(page.getByRole('button', { name: 'Вийти', exact: true })).toHaveCount(1);
  await page.getByRole('button', { name: 'Вийти', exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(logoutCalls).toBe(1);
});

test('backup navigation follows the backend availability contract for admin', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  let available = false;
  await page.clock.install();
  await page.route('**/api/session', route => route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin', brands: null } }));
  await page.route('**/api/system/backups/available', route => route.fulfill({ json: { available } }));
  await page.goto('/mc/settings?tab=overview');
  const nav = page.locator('#mc-navigation');
  const backups = nav.getByRole('link', { name: 'Резервні копії', exact: true });
  await expect(backups).toHaveCount(0);
  available = true;
  await page.clock.fastForward(31_000);
  await expect(backups).toBeVisible();
  available = false;
  await page.clock.fastForward(31_000);
  await expect(backups).toHaveCount(0);
});
