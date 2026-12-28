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

test('managed Knowledge writes, shared-file conflict and read-only opt scope respect the API permissions', async ({ page }) => {
  const requestPaths: string[] = [];
  const file = (name: string, writable: boolean) => ({name, directory:false, size:12, modified:1766480000, writable});
  const dir = (name: string) => ({name, directory:true, size:0, modified:0, writable:false});
  await page.route('**/api/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname.endsWith('/session')) return route.fulfill({ json:{authenticated:true,user:'admin',role:'admin'} });
    if (url.pathname.endsWith('/status')) return route.fulfill({ json:{version:'0.0.6.46',api_major:1,system:{state:'NORMAL'}} });
    if (url.pathname === '/api/files') {
      const path = url.searchParams.get('path');
      const scope = url.searchParams.get('scope');
      const managed = path === 'knowledge/hero';
      return route.fulfill({ json:{ scopes:['share','opt'], writable:managed, mkdir_allowed:false,
        entries:scope === 'opt' ? [file('VERSION',false)] : managed ? [file('book.txt',true)] : path === 'knowledge' ? [dir('hero')] : [dir('knowledge')] } });
    }
    if (url.pathname === '/api/files/delete') {
      requestPaths.push(req.postDataJSON().path);
      return route.fulfill({status:409,json:{ detail:'Knowledge file is linked to another source or character' }});
    }
    return route.fulfill({json:[]});
  });
  await page.goto('/mc/files');
  const panel = page.getByTestId('file-manager');
  await panel.getByRole('treeitem',{name:'knowledge'}).click();
  await panel.getByRole('treeitem',{name:'hero'}).click();
  await expect(panel.getByRole('button',{name:'Створити теку'})).toHaveCount(0);
  await expect(panel.locator('input[type=file]')).toBeEnabled();
  await panel.getByRole('button',{name:'Дії: book.txt'}).click();
  await page.getByRole('menuitem',{name:'Видалити'}).click();
  await panel.getByRole('alertdialog').getByRole('button',{name:'Видалити'}).click();
  await expect(panel.getByRole('alert')).toContainText('Файл використовується іншим персонажем');
  expect(requestPaths).toEqual(['knowledge/hero/book.txt']);
  await panel.getByRole('button',{name:'/opt/vertep',exact:true}).click();
  await expect(panel.getByText('VERSION',{exact:true})).toBeVisible();
  await expect(panel.locator('input[type=file]')).toHaveCount(0);
  await expect(panel.getByRole('button',{name:'Створити теку'})).toHaveCount(0);
  await panel.getByRole('button',{name:'Дії: VERSION'}).click();
  await expect(page.getByRole('menuitem',{name:'Скачати'})).toBeVisible();
  await expect(page.getByRole('menuitem',{name:'Видалити'})).toHaveCount(0);
  await expect(page.getByRole('menuitem',{name:'Перейменувати'})).toHaveCount(0);
});

test('moderator file manager is accessible from legacy V2/V3 links in the common navigation with English labels', async ({ page }) => {
  await page.addInitScript(() => { localStorage.setItem('vertep_language','en'); });
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/session')) return route.fulfill({json:{authenticated:true,user:'moderator',role:'moderator',brands:['own']}});
    if (url.pathname.endsWith('/status')) return route.fulfill({json:{version:'0.0.6.46',api_major:1,system:{state:'NORMAL'}}});
    if (url.pathname === '/api/files') return route.fulfill({json:{scopes:['share'],writable:false,mkdir_allowed:false,entries:[]}});
    return route.fulfill({json:[]});
  });
  await page.goto('/files');
  await expect(page).toHaveURL(/\/mc\/files$/);
  await expect(page.locator('#mc-navigation').getByRole('link',{name:'Media library',exact:true})).toBeVisible();
  const panel = page.getByTestId('file-manager');
  await expect(panel.getByText('Folder is empty')).toBeVisible();
  await expect(panel.getByRole('button',{name:'/opt/vertep'})).toHaveCount(0);
  await page.goto('/v3/files');
  await expect(page).toHaveURL(/\/mc\/files$/);
  await expect(page.locator('#mc-navigation').getByRole('link',{name:'Media library',exact:true})).toBeVisible();
  await expect(panel.getByText('Folder is empty')).toBeVisible();
});
