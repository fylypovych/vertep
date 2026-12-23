import { test, expect } from '@playwright/test';

test('file manager navigates, creates folders, uploads, downloads, renames and confirms deletion', async ({ page }) => {
  const file = (name: string) => ({name, directory: false, size: 3, modified: 1766480000, writable: true});
  let entries = [file('old.txt')];
  let uploaded = false;
  await page.route('**/api/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (url.pathname.endsWith('/status')) return route.fulfill({ json: {version:'0.0.6.37', api_major:1, system: {state: 'NORMAL'} } });
    if (url.pathname === '/api/files') {
      return route.fulfill({ json: { scopes: ['share','config','tls'], writable: url.searchParams.get('path') === 'inbox',
        entries: url.searchParams.get('path') === 'inbox' ? entries : [{name:'inbox', directory:true, size:0,writable: false}] }});
    }
    if (url.pathname === '/api/files/mkdir') {
      expect(request.postDataJSON().path).toBe('inbox/new-folder');
      entries.push({name:'new-folder',directory:true,size:0,writable:true});
      return route.fulfill({json:{}});
    }
    if (url.pathname === '/api/files/upload') {
      uploaded = url.searchParams.get('path') === 'inbox/new.txt';
      entries.push(file('new.txt'));
      return route.fulfill({json: {size:3}});
    }
    if (url.pathname === '/api/files/download') return route.fulfill({body:'abc', contentType:'application/octet-stream'});
    if (url.pathname === '/api/files/rename') {
      entries = entries.map(entry => entry.name === 'old.txt' ? file(request.postDataJSON().name) : entry);
      return route.fulfill({json:{}});
    }
    if (url.pathname === '/api/files/delete') {
      entries = entries.filter(entry => entry.name !== 'renamed.txt');
      return route.fulfill({json:{}});
    }
    return route.fulfill({json: []});
  });
  await page.goto('/mc/files');
  const panel = page.getByTestId('file-manager');
  await expect(panel).toBeVisible();
  await panel.getByRole('treeitem', {name:'inbox'}).click();
  await expect(panel.getByText('old.txt', {exact:true})).toBeVisible();
  await panel.getByRole('button', {name:'Створити теку'}).click();
  await panel.getByPlaceholder('Назва теки').fill('new-folder');
  await panel.getByRole('button', {name:'Зберегти', exact:true}).click();
  await expect(panel.locator('tr').filter({hasText:'new-folder'})).toBeVisible();
  await panel.locator('input[type=file]').setInputFiles({name:'new.txt', mimeType:'text/plain', buffer:Buffer.from('abc')});
  await expect(panel.getByText('new.txt', {exact:true})).toBeVisible();
  expect(uploaded).toBeTruthy();
  const old = panel.locator('tr').filter({hasText:'old.txt'});
  const downloadWait = page.waitForEvent('download');
  await old.getByRole('button', {name:'Дії'}).click();
  await page.getByRole('menuitem', {name:'Скачати'}).click();
  expect((await downloadWait).suggestedFilename()).toBe('old.txt');
  await old.getByRole('button', {name:'Дії'}).click();
  await page.getByRole('menuitem', {name:'Перейменувати'}).click();
  await panel.getByRole('textbox', {name:'Нова назва'}).fill('renamed.txt');
  await panel.getByRole('button', {name:'Зберегти', exact:true}).click();
  await expect(panel.getByText('renamed.txt', {exact:true})).toBeVisible();
  await panel.locator('tr').filter({hasText:'renamed.txt'}).getByRole('button', {name:'Дії'}).click();
  await page.getByRole('menuitem', {name:'Видалити'}).click();
  await panel.getByRole('alertdialog').getByRole('button', {name:'Видалити'}).click();
  await expect(panel.getByText('renamed.txt', {exact:true})).toHaveCount(0);
});

test('file manager sorts by column with folders first and shows readable sizes', async ({ page }) => {
  const entry = (name: string, size: number, modified: number, directory = false) => ({name, directory, size, modified, writable: false});
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: {version:'0.0.6.37', api_major:1, system: {state: 'NORMAL'} } });
    if (path === '/api/files') return route.fulfill({ json: { scopes: ['share'], writable: false, entries: [
      entry('a.bin', 5 * 1024 ** 2, 1766480000), entry('b.txt', 812, 1766490000), entry('z-dir', 4096, 1766470000, true)] } });
    return route.fulfill({json: []});
  });
  await page.goto('/mc/files');
  const panel = page.getByTestId('file-manager');
  const rows = panel.locator('tbody tr');
  await expect(rows).toHaveText([/z-dir\s*—/, /a\.bin\s*5 MB/, /b\.txt\s*812 B/]);
  await panel.getByRole('button', {name:'Розмір'}).click();
  await expect(rows).toHaveText([/z-dir/, /b\.txt/, /a\.bin/]);
  await panel.getByRole('button', {name:'Розмір'}).click();
  await expect(rows).toHaveText([/z-dir/, /a\.bin/, /b\.txt/]);
});
