import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    let data: unknown = [];
    if (path.endsWith('/session')) data = { authenticated: true, user: 'reader', role: 'moderator', brands: ['fixture'] };
    else if (path.endsWith('/modules/navigation')) data = { items: [
      { path: '/characters', label: 'Персонажі', admin_only: false },
      { path: '/modules/storyboard', label: 'Сторіборд', admin_only: false },
    ] };
    else if (path.endsWith('/status')) data = { system: { state: 'NORMAL' } };
    else if (path.endsWith('/modules/characters/v1/characters')) data = [{
      id: 'fixture-character', name: 'Персонаж тесту', owner_brand_id: 'fixture',
      active: true, is_owner: true, references: [], language: 'uk',
    }];
    else if (path.endsWith('/brands')) data = [{ id: 'fixture', name: 'Тестовий бренд' }];
    else if (path.endsWith('/nodes/fixture-worker')) data = {
      node_id: 'fixture-worker', node_name: 'fixture-worker', status: 'READY', is_core_local: false, capabilities: [],
    };
    else if (path.endsWith('/workers')) data = [{ node_name: 'fixture-worker', is_core_local: false, status: 'READY' }];
    else if (path.endsWith('/modules/ui-extensions')) data = { extensions: [{ module_id: 'storyboard', url: '/api/modules/ui/storyboard/index.html' }] };
    return route.fulfill({ json: data });
  });
  await page.route('**/api/modules/ui/storyboard/index.html', route => route.fulfill({
    contentType: 'text/html',
    headers: { 'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'" },
    body: readFileSync('../modules/storyboard/ui/index.html', 'utf8'),
  }));
});

for (const width of [1280, 390]) {
  test(`dedicated MC Worker detail, Characters and Storyboard at ${width}px`, async ({page}) => {
    await page.setViewportSize({width, height: 900});
    const renderErrors: string[] = [];
    page.on('pageerror', error => renderErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error' && message.text().includes('[GlobalErrorHandler]')) renderErrors.push(message.text());
    });
    await page.goto('/mc/workers/fixture-worker');
    const worker = page.locator('app-mc-worker-detail').getByTestId('worker-detail-page');
    await expect(worker.getByRole('heading', { name: 'fixture-worker', exact: true })).toBeVisible();
    await expect(worker.getByTestId('node-capabilities-save')).toBeDisabled();
    await expect(worker.getByTestId('node-update-state').locator('dd')).toHaveText(['Немає', '—', '—']);
    expect(renderErrors).toEqual([]);
    await expect(page.locator('app-worker-detail')).toHaveCount(0);
    await page.goto('/mc/characters');
    const chars = page.locator('app-mc-characters').getByTestId('characters-page');
    await expect(chars.getByText('Персонаж тесту')).toBeVisible();
    await expect(chars.getByTestId('create-character-button')).toBeDisabled();
    await expect(page.locator('app-characters')).toHaveCount(0);
    // The blurred header must layer the theme menu over the catalog actions.
    await page.getByTestId('mc-theme-toggle').click();
    await page.getByTestId('mc-theme-light').click();
    await page.getByTestId('mc-theme-toggle').click();
    await page.getByTestId('mc-theme-void').click();
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'void');
    await page.goto('/mc/storyboard');
    await expect(page).toHaveURL(/\/mc\/modules\/storyboard$/);
    const extension = page.locator('app-mc-module-extension').getByTestId('module-extension');
    const frame = extension.getByTestId('module-extension-frame');
    await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
    await expect(frame).toHaveAttribute('referrerpolicy', 'no-referrer');
    await expect(frame.contentFrame().getByRole('heading', { name: 'Бібліотека сценаріїв' })).toBeVisible();
    await page.getByTestId('mc-theme-toggle').click();
    await page.getByTestId('mc-theme-light').click();
    await expect(frame.contentFrame().locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  });
}
