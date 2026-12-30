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
    if (p === '/api/settings/request-limit') return route.fulfill({ json: { max_request_mb: 256, max_knowledge_mb: 30 } });
    if (p === CH) return route.fulfill({ json: character });
    if (p === `${CH}/knowledge/sources`) return route.fulfill({ json: [
      { source_id: 's1', title: 'Книга самогоноваріння', source_type: 'pdf', rights_status: 'owned', page_count: 12, created_at: new Date().toISOString() },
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
  const timeline = mem.getByTestId('memory-timeline-entry');
  await expect(timeline).toHaveText([/Знання.*Книга самогоноваріння/, /Набута з розмов.*Любить персики/]);
  await mem.getByTestId('memory-period').selectOption('7');
  await expect(timeline).toHaveText([/Книга самогоноваріння/]);
  await expect(mem.getByTestId('memory-acquired-item')).toHaveCount(0);
  await mem.getByTestId('memory-period').selectOption('0');
  await mem.getByTestId('memory-search').fill('ПЕРСИК');
  await expect(mem.getByTestId('memory-source')).toHaveCount(0);
  await expect(mem.getByTestId('memory-canon-item')).toHaveCount(1);
  await expect(mem.getByTestId('memory-acquired-item')).toHaveCount(1);
  await mem.getByTestId('memory-part').selectOption('canon');
  await expect(mem.getByTestId('memory-acquired')).toBeHidden();
  await mem.getByTestId('memory-part').selectOption('');
  await mem.getByTestId('memory-search').fill('');
  expect(calls.length).toBe(0);

  await mem.getByTestId('memory-upload-title').fill('Рецепти');
  await expect(mem.getByTestId('memory-upload-rights').locator('option')).toHaveText(['Канон', 'Власні', 'Загальні', 'Не підтверджені']);
  const hint = mem.getByTestId('memory-rights-hint');
  await expect(hint).toContainText('створили ви або ваша команда');
  await mem.getByTestId('memory-upload-rights').selectOption('unverified');
  await expect(hint).toContainText('в карантині');
  await mem.getByTestId('memory-upload-rights').selectOption('licensed');
  await mem.getByTestId('memory-upload-file').setInputFiles({ name: 'book.md', mimeType: 'text/markdown', buffer: Buffer.from('# hi') });
  // Choosing a file sends nothing until the person presses the button.
  await expect(mem.getByTestId('memory-upload-chosen')).toContainText('book.md');
  expect(calls.length).toBe(0);
  await mem.getByTestId('memory-upload-submit').click();
  await expect.poll(() => calls.length).toBe(1);
  expect(calls[0].p).toBe('/api/characters/hero/knowledge/upload');
  expect(calls[0].body).toEqual({ title: 'Рецепти', filename: 'book.md', source_type: 'markdown', data_base64: Buffer.from('# hi').toString('base64'), rights_status: 'licensed', canon: true });

  // A file above the limit is explained before anything is sent.
  await mem.getByTestId('memory-upload-file').setInputFiles({ name: 'big.docx', mimeType: 'application/octet-stream', buffer: Buffer.alloc(30 * 1024 * 1024 + 1) });
  await expect(mem.getByTestId('memory-message')).toContainText('більший за 30 МБ');
  await expect(mem.getByTestId('memory-upload-submit')).toBeDisabled();
  expect(calls.length).toBe(1);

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

test('канон: «Погодити всі» погоджує лише записи, що чекають, а відхилені не показуються', async ({ page }) => {
  const approved: string[] = [];
  const items = [['c1', 'draft'], ['c2', 'draft'], ['c3', 'approved'], ['c4', 'blocked'], ['c5', 'deleted']];
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version', 'mc'); });
  await page.route('**/api/**', route => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (p === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (p === CH) return route.fulfill({ json: character });
    if (p === `${CH}/knowledge/items`) return route.fulfill({ json: items.map(([item_id, status]) => ({ item_id, title: item_id, content: item_id, status: approved.includes(item_id) ? 'approved' : status })) });
    if (p.endsWith('/approve')) { approved.push(p.split('/').at(-2)!); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: route.request().method() === 'GET' ? [] : {} });
  });
  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  await page.getByRole('tab', { name: "Пам'ять", exact: true }).click({ timeout: 20000 });
  const mem = page.getByTestId('character-memory');
  await expect(mem.getByTestId('memory-canon-item')).toHaveCount(3);
  await mem.getByTestId('memory-approve-all').click();
  expect(approved).toEqual([]);
  await page.getByRole('dialog').getByRole('button', { name: 'Погодити всі' }).click();
  await expect(mem.getByTestId('memory-approve-all')).toHaveCount(0);
  expect(approved).toEqual(['c1', 'c2']);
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

test('shared Knowledge is attached by source ID and blocked physical deletion is explained in the UI', async ({ page }) => {
  const cp = '/api/modules/characters/v1/characters';
  const calls: unknown[] = [];
  const original = {source_id:'src-own',title:'Original',source_type:'text',rights_status:'owned',page_count:1,file_path:'knowledge/hero/src-own.txt',linked:false};
  const donor = {source_id:'src-donor',title:'Donor book',source_type:'text',rights_status:'owned',page_count:1,file_path:'knowledge/donor/src-donor.txt',linked:false};
  let attached = false;
  let detached = false;
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version','mc'); });
  await page.route('**/api/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    const p = url.pathname;
    if (p === '/api/session') return route.fulfill({json:{authenticated:true,user:'admin',role:'admin'}});
    if (p === '/api/setup') return route.fulfill({json:{configured:true}});
    if (p === CH) return route.fulfill({json:character});
    if (p === cp) return route.fulfill({json:[character,{id:'donor',name:'Donor',owner_brand_id:'vertep',active:true}]});
    if (p === cp + '/donor/knowledge/sources') return route.fulfill({json:[donor]});
    if (p === CH + '/knowledge/sources') {
      if (req.method() === 'POST') {
        calls.push(req.postDataJSON());
        detached = !!req.postDataJSON().unlink_source_id;
        attached = !detached;
        return route.fulfill({json:{}});
      }
      return route.fulfill({json:attached ? [original,{...donor,source_id:'src-linked',linked:true}] : [original]});
    }
    if (p === CH + '/knowledge/sources/src-own' && req.method() === 'DELETE') {
      return route.fulfill({status:409,json:{error:'Knowledge file is linked to another source or character'}});
    }
    return route.fulfill({json:[]});
  });
  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  await page.getByRole('tab',{name:"Пам'ять"}).click();
  const mem = page.getByTestId('character-memory');
  await mem.getByTestId('memory-link-picker').click();
  await mem.getByTestId('memory-link-character').selectOption('donor');
  await mem.getByTestId('memory-link-source').selectOption('src-donor');
  await mem.getByTestId('memory-link-submit').click();
  await expect(mem.getByTestId('memory-source')).toHaveCount(2);
  expect(calls[0]).toEqual({link_character_id:'donor',link_source_id:'src-donor'});
  await mem.getByTestId('memory-delete-source').click();
  await page.getByRole('dialog').getByRole('button',{name:'Видалити'}).click();
  await expect(mem.getByTestId('memory-message')).toContainText('Файл використовується іншим персонажем');
  await mem.getByTestId('memory-detach').click();
  await page.getByRole('dialog').getByRole('button',{name:'Від’єднати'}).click();
  await expect(mem.getByTestId('memory-source')).toHaveCount(1);
  await expect(mem.getByTestId('memory-detach')).toHaveCount(0);
  expect(calls[1]).toEqual({unlink_source_id:'src-linked'});
});

test('PDF надсилається файлом, показує обробку, потім джерело або причину невдачі', async ({ page }) => {
  let state: 'none' | 'queued' | 'processing' | 'failed' | 'done' = 'none';
  let sent = '';
  await page.addInitScript(() => { localStorage.setItem('vertep_ui_version', 'mc'); });
  await page.route('**/api/**', route => {
    const req = route.request();
    const p = new URL(req.url()).pathname;
    if (p === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (p === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (p === '/api/settings/request-limit') return route.fulfill({ json: { max_request_mb: 256, max_file_mb: 2, max_knowledge_mb: 1 } });
    if (p === CH) return route.fulfill({ json: character });
    if (p === '/api/characters/hero/knowledge/upload-pdf') {
      sent = `${req.headers()['content-type']} ${req.postDataBuffer()?.toString('latin1').slice(0, 900)}`;
      state = 'queued';
      return route.fulfill({ status: 202, json: { task_id: 't1' } });
    }
    if (p === '/api/characters/hero/knowledge/conversions') return route.fulfill({ json: state !== 'none' && state !== 'done'
      ? [{ task_id: 't1', title: 'Книга', status: state, error: state === 'failed' ? 'У PDF немає тексту' : '' }] : [] });
    if (p === `${CH}/knowledge/sources`) return route.fulfill({ json: state === 'done'
      ? [{ source_id: 's1', title: 'Книга', source_type: 'markdown', rights_status: 'owned', page_count: 9 }] : [] });
    return route.fulfill({ json: req.method() === 'GET' ? [] : {} });
  });
  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  await page.getByRole('tab', { name: "Пам'ять" }).click({ timeout: 20000 });
  const mem = page.getByTestId('character-memory');
  const file = mem.getByTestId('memory-upload-file');
  await file.setInputFiles({ name: 'big.pdf', mimeType: 'application/pdf', buffer: Buffer.alloc(2 * 1024 * 1024 + 1) });
  await expect(mem.getByTestId('memory-message')).toContainText('більший за 2 МБ');
  expect(sent).toBe('');
  // Larger than the limit of other formats, still accepted.
  await file.setInputFiles({ name: 'Книга.pdf', mimeType: 'application/pdf', buffer: Buffer.alloc(1024 * 1024 + 1, 'x') });
  await mem.getByTestId('memory-upload-submit').click();
  await expect(mem.getByTestId('memory-conversion')).toContainText('У черзі');
  await expect(mem.getByTestId('memory-upload-submit')).toBeDisabled();
  state = 'processing';
  await expect(mem.getByTestId('memory-conversion')).toContainText('Обробляється', { timeout: 8000 });
  expect(sent).toContain('multipart/form-data; boundary=');
  state = 'done';
  await expect(mem.getByTestId('memory-source')).toContainText('markdown', { timeout: 8000 });
  await expect(mem.getByTestId('memory-conversion')).toHaveCount(0);
  await file.setInputFiles({ name: 'scan.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-') });
  await mem.getByTestId('memory-upload-submit').click();
  await expect(mem.getByTestId('memory-conversion')).toBeVisible();
  state = 'failed';
  await expect(mem.getByTestId('memory-conversion')).toContainText('У PDF немає тексту', { timeout: 8000 });
});
