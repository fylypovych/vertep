import { expect, test } from '@playwright/test';

test('Jobs stays open on Published and manual collapse is preserved', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    }
    if (pathname === '/api/modules/navigation') {
      return route.fulfill({ json: { items: [{ path: '/published', label: 'Опубліковано' }] } });
    }
    if (pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    return route.fulfill({ json: [] });
  });

  await page.goto('/mc/jobs');
  const nav = page.locator('#mc-navigation');
  const jobs = nav.getByRole('button', { name: 'Завдання', exact: true });
  const published = nav.getByRole('link', { name: 'Опубліковано', exact: true });
  await expect(jobs).toHaveAttribute('aria-expanded', 'true');
  await published.click();
  await expect(page).toHaveURL(/\/mc\/published$/);
  await expect(jobs).toHaveAttribute('aria-expanded', 'true');
  await expect(nav.getByRole('link', { name: 'Дошка завдань', exact: true })).toBeVisible();

  await jobs.click();
  await expect(jobs).toHaveAttribute('aria-expanded', 'false');
  await page.goBack();
  await expect(page).toHaveURL(/\/mc\/jobs$/);
  await expect(jobs).toHaveAttribute('aria-expanded', 'false');
});
