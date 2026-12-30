import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { activeModules } from './module-menu';

const PIXEL = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';

test('Сторіборд: сторінка без внутрішнього вікна, дії із завданням виконує панель', async ({ page }) => {
  const writes: string[] = [];
  const details: string[] = [];
  let current = 2;
  const base = { brand_id: 'b1', character_id: 'hero', character_owner_brands: [], active_version: 2, active_status: 'pending_approval', versions: 1, scenes: 1 };
  let jobs = [
    { ...base, job_id: 'j1', topic: 'На погодженні', status: 'STORYBOARD_PENDING_APPROVAL' },
    { ...base, job_id: 'j2', topic: 'Скасоване', status: 'CANCELLED' },
  ];
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version', 'mc'); });
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() !== 'GET') writes.push(`${request.method()} ${path}`);
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/modules/ui-extensions') return route.fulfill({ json: { extensions: [
      { module_id: 'storyboard', url: '/api/modules/ui/storyboard/index.html', api_base: '/api/modules/storyboard/v1' }] } });
    if (path === '/api/modules/ui/storyboard/index.html') return route.fulfill({
      contentType: 'text/html',
      headers: { 'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'" },
      body: readFileSync('../modules/storyboard/ui/index.html', 'utf8') });
    if (path === '/api/modules/storyboard/v1/storyboards') return route.fulfill({ json: jobs });
    if (path.startsWith('/api/modules/storyboard/v1/storyboards/')) details.push(path);
    if (path.startsWith('/api/modules/storyboard/v1/storyboards/')) return route.fulfill({ json: { active_version: 2,
      storyboards: [{ version: 2, scenes: Array.from({ length: 30 }, (_, i) => ({ prompt: `Сцена ${i}`, duration: 5, image: i ? null : { artifact_id: 'art-1' } })) }] } });
    if (path.endsWith('/artifacts/art-1/download')) return route.fulfill({ contentType: 'image/png', body: Buffer.from(PIXEL, 'base64') });
    const job = jobs.find(item => path.startsWith(`/api/jobs/${item.job_id}`));
    if (job && request.method() === 'DELETE') { jobs = jobs.filter(item => item !== job); return route.fulfill({ json: { deleted: job.job_id } }); }
    if (job && path.endsWith('/storyboards/approve')) { job.status = 'STORYBOARD_APPROVED'; return route.fulfill({ json: job }); }
    if (job) return route.fulfill({ json: { ...job, active_storyboard_version: current, active_image_version: 1 } });
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/modules/storyboard');
  const frame = page.getByTestId('module-extension-frame');
  const content = frame.contentFrame();
  const cards = content.locator('#list .card');
  await expect(cards).toHaveCount(2, { timeout: 20000 });

  // The frame is as tall as its content, has no border and shows the panel background.
  await expect.poll(() => frame.evaluate(el => el.clientHeight)).toBeGreaterThan(1200);
  expect(await content.locator('html').evaluate(el => el.scrollHeight <= el.clientHeight + 1)).toBe(true);
  await expect(frame).toHaveCSS('border-top-width', '0px');
  await expect(content.locator('body')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');

  await expect(cards.nth(0).getByRole('button')).toHaveText(['Затвердити', 'Запросити правки', 'Відхилити', 'Відкрити завдання']);
  await expect(cards.nth(1).getByRole('button')).toHaveText(['Відкрити завдання', 'Видалити']);
  await expect(cards.nth(1)).toContainText('Скасовано');

  // A frame reaches the isolated page only as a small copy made by the panel.
  await expect(cards.nth(0).locator('img.frame')).toHaveAttribute('src', /^data:image\/jpeg;base64,/);

  // CORE already has version 3 while the page still shows version 2.
  current = 3;
  await cards.nth(0).getByRole('button', { name: 'Затвердити' }).click();
  await expect(page.getByText('Стан завдання змінився')).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  current = 2;
  await expect(page.getByText('Стан завдання змінився')).toHaveCount(0, { timeout: 15000 });

  await cards.nth(0).getByRole('button', { name: 'Затвердити' }).click();
  await expect(page.getByRole('dialog')).toContainText('Затвердити розкадровку');
  await expect(page.getByRole('dialog')).toContainText('«На погодженні» · j1 · b1 · v2');
  expect(writes).toEqual([]);
  await page.getByRole('dialog').getByRole('button', { name: 'Підтвердити' }).click();
  await expect(cards.nth(0)).toContainText('Затверджено');
  expect(writes).toEqual(['POST /api/jobs/j1/storyboards/approve']);

  // A stale or forged request is refused by the panel's own check of the job.
  await cards.nth(1).evaluate(() => window.parent.postMessage({ type: 'vertep-module-job', job_id: 'j2', action: 'approve' }, '*'));
  await expect(page.getByText('Стан завдання змінився')).toBeVisible();
  expect(writes).toHaveLength(1);

  // Only the deleted card goes: the others are neither requested nor drawn again.
  await cards.nth(0).evaluate(card => card.setAttribute('data-kept', ''));
  details.length = 0;
  await cards.nth(1).getByRole('button', { name: 'Видалити' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Підтвердити' }).click();
  await expect(cards).toHaveCount(1);
  expect(writes).toContain('DELETE /api/jobs/j2');
  await expect(cards.nth(0)).toHaveAttribute('data-kept', '');
  expect(details).toEqual([]);
  await cards.nth(0).getByRole('button', { name: 'Відкрити завдання' }).click();
  await expect(page).toHaveURL(/\/mc\/jobs\/j1$/);
});
