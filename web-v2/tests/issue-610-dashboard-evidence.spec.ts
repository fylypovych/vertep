import { expect, test } from '@playwright/test';

for (const width of [1280, 390]) {
  for (const theme of ['void', 'light']) {
    test(`MC Dashboard evidence: ${theme} at ${width}px`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript(activeTheme => {
        localStorage.setItem('vertep_ui_version', 'mc');
        localStorage.setItem('vertep_mc_theme', activeTheme);
        localStorage.setItem('vertep_language', 'en');
      }, theme);
      await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
      await page.route('**/api/**', route => {
        const { pathname } = new URL(route.request().url());
        if (pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin', brands: [] } });
        if (pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
        if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' }, resources: { cpu: 33, ram: 50, disk: 24 } } });
        return route.fulfill({ json: [] });
      });
      await page.goto('/mc');
      await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
      await expect(page.getByTestId('resources')).toContainText('33');
      await expect(page.getByTestId('job-statuses')).toBeVisible();
      await expect(page.getByText('Normal mode', { exact: true })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`dashboard-${theme}-${width}.png`), fullPage: true, animations: 'disabled' });
    });
  }
}
