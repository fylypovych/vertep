import { expect, Page, test } from '@playwright/test';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j3H8AAAAASUVORK5CYII=', 'base64');

/** One folder with writable media and documents, served for every media view. */
async function open(page: Page, view: string, refused = '') {
  const state = {
    deleted: [] as string[], renamed: [] as object[], uploaded: [] as string[],
    names: ['a.png', 'b.png', 'c.png', 'a.pdf', 'b.pdf', 'c.pdf'],
  };
  await page.route('**/api/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (url.pathname === '/api/status') return route.fulfill({ json: { version: '0.0.6.56', api_major: 1, system: { state: 'NORMAL' } } });
    if (url.pathname === '/api/files') return route.fulfill({ json: { scopes: ['share'], writable: true, mkdir_allowed: true, entries: [
      { name: 'folder', directory: true, writable: false, size: 0, modified: 1766480000 },
      // Just above 2 MiB: such images used to stay without a thumbnail.
      ...state.names.map(name => ({ name, directory: false, writable: true, size: 2.1 * 1024 * 1024, modified: 1766480000 })),
    ] } });
    if (url.pathname === '/api/files/download') return route.fulfill({ body: png, contentType: 'application/octet-stream' });
    if (url.pathname === '/api/files/delete') {
      const path = req.postDataJSON().path as string;
      state.deleted.push(path);
      if (refused && path.endsWith(refused)) return route.fulfill({ status: 409, json: { detail: 'Назву вже зайнято або тека не порожня' } });
      state.names = state.names.filter(name => !path.endsWith(name));
      return route.fulfill({ json: {} });
    }
    if (url.pathname === '/api/files/rename') { state.renamed.push(req.postDataJSON()); return route.fulfill({ json: {} }); }
    if (url.pathname === '/api/files/upload') { state.uploaded.push(url.searchParams.get('path')!); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files' + (view === 'files' ? '' : '?view=' + view));
  const panel = page.getByTestId('file-manager');
  await expect(panel.getByTestId('media-entry-folder')).toBeVisible();
  return { panel, state };
}

for (const [view, root, ext] of [['files', '', 'pdf'], ['gallery', 'library/', 'png'], ['library', 'library/', 'pdf'], ['knowledge', 'knowledge/', 'pdf']]) {
  test(`${view}: layouts, context menu and bulk selection`, async ({ page }) => {
    const { panel, state } = await open(page, view);
    const item = (name: string) => panel.getByTestId('media-entry-' + name);

    for (const layout of ['list', 'table', 'tiles']) {
      await panel.getByTestId('media-layout-' + layout).click();
      await expect(panel.getByTestId('media-layout-' + layout)).toHaveAttribute('aria-pressed', 'true');
      await expect(panel.locator('table')).toHaveCount(layout === 'table' ? 1 : 0);
      await item('a.' + ext).click({ button: 'right' });
      await expect(page.getByRole('menuitem')).toHaveText(['Скачати', 'Перейменувати', 'Видалити', 'Вибрати']);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('menu')).toHaveCount(0);
    }
    await page.reload();
    await expect(panel.getByTestId('media-layout-tiles')).toHaveAttribute('aria-pressed', 'true');

    await item('folder').click({ button: 'right' });
    await expect(page.getByRole('menuitem')).toHaveText(['Відкрити', 'Вибрати']);
    await page.keyboard.press('Escape');

    await item('a.' + ext).click({ button: 'right' });
    await page.getByRole('menuitem', { name: 'Перейменувати' }).click();
    await expect(panel.getByRole('textbox', { name: 'Нова назва' })).toBeFocused();
    await panel.getByRole('textbox', { name: 'Нова назва' }).fill('new.' + ext);
    await panel.getByRole('button', { name: 'Зберегти' }).click();
    await expect.poll(() => state.renamed).toEqual([{ path: `${root}a.${ext}`, name: 'new.' + ext, scope: 'share' }]);

    await panel.getByRole('checkbox', { name: 'Вибрати: a.' + ext }).check();
    await panel.getByRole('checkbox', { name: 'Вибрати: b.' + ext }).check();
    await expect(panel.getByTestId('media-selection')).toContainText('Вибрано: 2');
    await item('b.' + ext).click({ button: 'right' });
    await expect(page.getByRole('menuitem')).toHaveText(['Скачати', 'Видалити', 'Зняти виділення']);
    await page.getByRole('menuitem', { name: 'Видалити' }).click();
    expect(state.deleted).toEqual([]);
    await panel.getByRole('alertdialog').getByRole('button', { name: 'Видалити' }).click();
    await expect(item('a.' + ext)).toHaveCount(0);
    await expect(item('c.' + ext)).toBeVisible();
    expect(state.deleted).toEqual([`${root}a.${ext}`, `${root}b.${ext}`]);
    await expect(panel.getByTestId('media-selection')).toHaveCount(0);

    // Empty space: actions of the current folder.
    const items = panel.getByTestId('media-items');
    const box = (await items.boundingBox())!;
    await items.click({ button: 'right', position: { x: box.width - 3, y: 3 } });
    await expect(page.getByRole('menuitem')).toHaveText(['Створити теку', 'Завантажити файл', 'Вибрати все', 'Оновити']);
    const chooser = page.waitForEvent('filechooser');
    await page.getByRole('menuitem', { name: 'Завантажити файл' }).click();
    await (await chooser).setFiles({ name: 'up.' + ext, mimeType: 'application/octet-stream', buffer: png });
    await expect.poll(() => state.uploaded).toEqual([`${root}up.${ext}`]);
  });
}

test('a refused bulk deletion names the file and still deletes the rest; hidden files are never selected', async ({ page }) => {
  const { panel, state } = await open(page, 'gallery', 'b.png');
  await panel.getByRole('button', { name: 'Вибрати все' }).click();
  await expect(panel.getByTestId('media-selection')).toContainText('Вибрано: 4');
  // The protected folder is part of the selection, so nothing can be deleted at once.
  await expect(panel.getByTestId('media-selection').getByRole('button', { name: 'Видалити' })).toHaveCount(0);
  await panel.getByRole('checkbox', { name: 'Вибрати: folder' }).uncheck();
  await panel.getByTestId('media-selection').getByRole('button', { name: 'Видалити' }).click();
  await panel.getByRole('alertdialog').getByRole('button', { name: 'Видалити' }).click();
  await expect(panel.getByRole('alert')).toContainText('Не вдалося обробити: b.png');
  expect(state.deleted).toEqual(['library/a.png', 'library/b.png', 'library/c.png']);
  await expect(panel.getByTestId('media-entry-b.png')).toBeVisible();
  await expect(panel.getByTestId('media-entry-a.png')).toHaveCount(0);
});

test('images above 2 MiB have a thumbnail and selected files are downloaded together', async ({ page }) => {
  const { panel } = await open(page, 'gallery');
  await expect(panel.getByRole('img', { name: 'a.png' })).toBeVisible();
  await panel.getByRole('checkbox', { name: 'Вибрати: a.png' }).check();
  await panel.getByRole('checkbox', { name: 'Вибрати: c.png' }).check();
  const names: string[] = [];
  page.on('download', download => names.push(download.suggestedFilename()));
  await panel.getByTestId('media-selection').getByRole('button', { name: 'Скачати' }).click();
  await expect.poll(() => names.sort()).toEqual(['a.png', 'c.png']);
});

test('a click selects one file, Ctrl adds and Shift selects a range; Ctrl does not open a folder', async ({ page }) => {
  const { panel } = await open(page, 'files');
  const item = (name: string) => panel.getByTestId('media-entry-' + name);
  const selection = panel.getByTestId('media-selection');
  await item('a.png').click();
  await item('b.png').click();
  await expect(selection).toContainText('Вибрано: 1');
  await item('folder').click({ modifiers: ['Control'] });
  await expect(selection).toContainText('Вибрано: 2');
  await item('a.pdf').click();
  await item('b.pdf').click({ modifiers: ['Shift'] }); // sorted: a.pdf, a.png, b.pdf
  await expect(selection).toContainText('Вибрано: 3');
  await expect(panel.getByTestId('media-status')).toContainText('6.3 MB');
  await selection.getByRole('button', { name: 'Зняти виділення' }).click();
  await expect(selection).toHaveCount(0);
});
