import { expect, test } from '@playwright/test';

for (const persisted of ['not json', 'null', '{"group":"Система"}', '[1,"Система"]']) {
  test(`MC rail stays usable with saved collapse value ${persisted}`, async ({ page }) => {
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    await page.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
      if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (path.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
      if (path.endsWith('/modules/navigation')) return route.fulfill({ json: { items: [] } });
      return route.fulfill({ json: [] });
    });
    await page.addInitScript(value => localStorage.setItem('mc-nav-collapsed', value), persisted);
    await page.goto('/mc/jobs');
    const rail = page.getByRole('navigation', { name: 'Навігація' });
    await expect(rail).toBeVisible();
    const group = rail.getByRole('button', { name: 'Система', exact: true });
    const wasCollapsed = persisted.startsWith('[');
    await expect(group).toHaveAttribute('aria-expanded', wasCollapsed ? 'false' : 'true');
    await group.click();
    await expect(group).toHaveAttribute('aria-expanded', wasCollapsed ? 'true' : 'false');
    await expect(page.getByTestId('jobs-page')).toBeVisible();
  });
}
