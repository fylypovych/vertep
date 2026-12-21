import { expect, test } from '@playwright/test';
import { activeModules } from './module-menu';

const CH = '/api/modules/characters/v1/characters/hero';
const character = { id: 'hero', name: 'Герой', owner_brand_id: 'vertep', enabled: true, is_owner: true, voice: { provider: 'none' }, visual: {}, references: [] };

test('картка персонажа: вкладка «Пам\'ять» з трьома частинами та діями', async ({ page }) => {
  const calls: { m: string; p: string; body: unknown }[] = [];
  let acquired = [{ item_id: 'a1', body: 'Любить персики', occurred_at: '2026-12-01T10:00:00Z' }];
  let canon = [
    { item_id: 'c1', title: 'Ролик про самогонку з персиків', content: 'Герой показав рецепт', status: 'draft', provenance: { job_id: 'job-1' } },
  ];
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version', 'mc'); });
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), r => r.abort());
  await page.route('**/api/**', route => {
    const req = route.request();
    const u = new URL(req.url());
    const p = u.pathname;
    if (req.method() !== 'GET') calls.push({ m: req.method(), p, body: req.postDataJSON() });
    if (p === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (p === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (p === CH) return route.fulfill({ json: character });
    if (p === `${CH}/knowledge/sources`) return route.fulfill({ json: [
      { source_id: 's1', title: 'Книга самогоноваріння', source_type: 'pdf', rights_status: 'owned', page_count: 12 },
      { source_id: 's2', title: 'Чужий файл', source_type: 'text', rights_status: 'unverified', quarantine_reason: 'права не підтверджено' },
    ] });
    if (p === `${CH}/knowledge/items`) return route.fulfill({ json: canon });
    if (p === `${CH}/memory/acquired`) return route.fulfill({ json: acquired });
    if (p === `${CH.replace('/modules/characters/v1', '')}/knowledge/upload`) return route.fulfill({ status: 202, json: { source: {}, extraction: {} } });
    if (p.endsWith('/approve')) { canon = canon.map(i => ({ ...i, status: 'approved' })); return route.fulfill({ json: {} }); }
    if (p.endsWith('/forget')) { acquired = []; return route.fulfill({ json: {} }); }
    return route.fulfill({ json: req.method() === 'GET' ? [] : {} });
  });

  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  const mem = page.getByTestId('character-memory');
  const tab = page.getByRole('tab', { name: "Пам'ять", exact: true });
  await expect(tab).toBeVisible({ timeout: 20000 });
  await expect(mem).toHaveCount(0);
  await page.getByTestId('character-name').fill('Незбережене');
  await tab.click();
  await expect(page.getByTestId('character-profile')).toBeHidden();
  await expect(mem.getByRole('heading', { name: "Пам'ять", exact: true })).toBeVisible();
  await expect(mem).not.toContainText('{{');
  await expect(mem).toBeVisible({ timeout: 20000 });
  await expect(mem.getByTestId('memory-source')).toHaveCount(2);
  await expect(mem.getByTestId('memory-source').first()).toContainText('розібрано');
  await expect(mem.getByTestId('memory-source').last()).toContainText('У карантині');
  await expect(mem.getByTestId('memory-canon-item')).toContainText('на погодженні');
  await expect(mem.getByTestId('memory-canon-item')).toContainText('з ролика');
  await expect(mem.getByTestId('memory-acquired-item')).toContainText('Любить персики');
  expect(calls.length).toBe(0);

  await mem.getByTestId('memory-upload-title').fill('Рецепти');
  await mem.getByTestId('memory-upload-rights').selectOption('licensed');
  await mem.getByTestId('memory-upload-file').setInputFiles({ name: 'book.md', mimeType: 'text/markdown', buffer: Buffer.from('# hi') });
  await expect.poll(() => calls.length).toBe(1);
  expect(calls[0].p).toBe('/api/characters/hero/knowledge/upload');
  expect(calls[0].body).toEqual({ title: 'Рецепти', filename: 'book.md', source_type: 'markdown', data_base64: Buffer.from('# hi').toString('base64'), rights_status: 'licensed' });

  await mem.getByTestId('memory-approve').click();
  await expect.poll(() => calls.some(c => c.p === `${CH}/knowledge/items/c1/approve`)).toBe(true);
  await expect(mem.getByTestId('memory-canon-item')).toContainText('у каноні');

  await mem.getByTestId('memory-forget').click();
  await page.getByRole('dialog').getByRole('button', { name: 'Забути' }).click();
  await expect.poll(() => calls.some(c => c.p === `${CH}/memory/acquired/a1/forget`)).toBe(true);
  await expect(mem.getByTestId('memory-acquired-item')).toHaveCount(0);
  await page.getByRole('tab', { name: 'Профіль' }).click();
  await expect(page.getByTestId('character-name')).toHaveValue('Незбережене');
});

test('картка персонажа: «Перенести в канон» і недоступний модуль', async ({ page }) => {
  const calls: string[] = [];
  let down = false;
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version', 'mc'); });
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), r => r.abort());
  await page.route('**/api/**', route => {
    const req = route.request();
    const p = new URL(req.url()).pathname;
    if (p === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (p === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (p === CH) return route.fulfill({ json: character });
    if (p.startsWith(`${CH}/`) && down) return route.fulfill({ status: 503, json: { detail: 'down' } });
    if (p === `${CH}/memory/acquired`) return route.fulfill({ json: [{ item_id: 'a1', body: 'Факт', occurred_at: '2026-12-01T10:00:00Z' }] });
    if (p.endsWith('/canon')) { calls.push(p); down = true; return route.fulfill({ json: {} }); }
    return route.fulfill({ json: req.method() === 'GET' ? [] : {} });
  });
  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  await page.getByRole('tab', { name: "Пам'ять" }).click();
  await page.getByTestId('memory-to-canon').click();
  await expect.poll(() => calls).toEqual([`${CH}/memory/acquired/a1/canon`]);
  await expect(page.getByTestId('memory-unavailable')).toContainText('модуль Characters не працює');
});
