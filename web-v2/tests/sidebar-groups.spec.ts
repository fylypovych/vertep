import { activeModules } from './module-menu';
import { test, expect, Page } from '@playwright/test';

async function open(page: Page, role: string, path = '/jobs') {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname;
    if (url.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: role, username: role, role } });
    if (url.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (url.endsWith('/queue')) return route.fulfill({ json: { ready: [], inflight: [], dead_letter: [] } });
    return route.fulfill({ json: route.request().method() === 'GET' ? [] : {} });
  });
  await activeModules(page);
  await page.goto(path);
}

/** Top-level items of each common navigation group; exclude disclosed child links. */
const menu = (page: Page) => page.locator('#mc-navigation').evaluate((nav: HTMLElement) => {
  const result: Record<string, string[]> = {};
  for (const section of nav.querySelectorAll(':scope > section')) {
    const title = section.querySelector('h2 button')?.textContent?.trim().replace(/\s*⌄$/, '').trim() || '';
    result[title] = Array.from(section.querySelectorAll(':scope > a:not(.ml-6), :scope > button'))
      .map(item => item.getAttribute('aria-label') || item.textContent?.trim() || '');
  }
  return result;
});

const WORK = ['Дашборд', 'Завдання', 'Опубліковане'];
const CONTENT = ['Бренди', 'Персонажі', 'Шаблони обробки', 'Медіатека', 'Знання'];
const SYSTEM = ['Стан системи', 'Вузли', 'Модулі', 'Оновлення', 'Резервні копії', 'Обслуговування', 'Алерти', 'Логи'];
const SETTINGS = ['Системні параметри', 'Системний стан', 'Загальне', 'Конвеєр', 'Моделі', 'Розподіл задач', 'Інтеграції', 'Доступ'];

test('#518/#673: єдине згруповане меню у погодженому порядку', async ({ page }) => {
  await open(page, 'admin');
  const nav = page.locator('#mc-navigation');
  await expect(nav.getByRole('link', {name:'Бренди', exact:true})).toBeVisible();
  await expect(nav.locator('a[href="/mc/settings?tab=backup"]')).toBeVisible();
  const groups = await menu(page);
  expect(Object.keys(groups)).toEqual(['Робота', 'Контент', 'Система', 'Налаштування']);
  expect(groups['Робота']).toEqual(WORK);
  expect(groups['Контент']).toEqual(CONTENT);
  expect(groups['Система']).toEqual(SYSTEM);
  expect(groups['Налаштування']).toEqual(SETTINGS);
  const labels = Object.values(groups).flat();
  expect(new Set(labels).size).toBe(labels.length);
});

test('#518/#673: меню, канонічні маршрути, заголовок і єдине виділення', async ({ page }) => {
  await open(page, 'admin', '/jobs');
  const nav = page.locator('#mc-navigation');
  const cases: [string, string][] = [
    ['/mc/queue', 'Черга виконання'], ['/mc/jobs', 'Завдання'],
    ['/mc/workflows', 'Шаблони обробки'], ['/mc', 'Дашборд'],
    ['/mc/health', 'Стан системи'], ['/mc/modules', 'Модулі'],
  ];
  for (const [url, title] of cases) {
    const item = nav.locator(`a[href="${url}"]`);
    await item.click({ timeout: 20000 });
    await expect(page).toHaveURL(u => u.pathname === url);
    await expect(item).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('.mc-breadcrumb [aria-current="page"]')).toHaveText(title);
    await expect(nav.locator('a[aria-current="page"]')).toHaveCount(1);
  }
  await nav.locator('button.mc-nav-link[aria-label="Оновлення"]').click();
  await nav.locator('a[href="/mc/settings?tab=update"]').click();
  await expect(page).toHaveURL(/\/mc\/settings\?tab=update$/);
  await nav.locator('button.mc-nav-link[aria-label="Конвеєр"]').click();
  await nav.locator('a[href="/mc/settings?tab=workflow-mode"]').click();
  await expect(page).toHaveURL(/\/mc\/settings\?tab=workflow-mode$/);
});

test('#518: модератор бачить лише дозволені пункти в тому самому порядку', async ({ page }) => {
  await open(page, 'moderator');
  const nav = page.locator('#mc-navigation');
  await expect(nav.locator('a[href="/mc/workers"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/brands"]')).toBeVisible();
  const groups = await menu(page);
  expect(Object.keys(groups)).toEqual(['Робота', 'Контент', 'Система']);
  expect(groups['Робота']).toEqual(WORK);
  expect(groups['Контент']).toEqual(CONTENT);
  expect(groups['Система']).toEqual(['Стан системи', 'Вузли', 'Модулі', 'Алерти', 'Логи']);
  await expect(nav.locator('a[href^="/mc/settings"]')).toHaveCount(0);
});

test('сторінки модулів є в меню й відкриваються лише поки модуль активний', async ({ page }) => {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname;
    if (url.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', username: 'admin', role: 'admin' } });
    if (url.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    return route.fulfill({ json: route.request().method() === 'GET' ? [] : {} });
  });
  await activeModules(page, [
    { module_id: 'brands', id: 'brands', label: 'Бренди', path: '/brands', group: 'content', admin_only: false },
    { module_id: 'demo', id: 'demo', label: 'Демо', path: '/modules/demo', group: 'modules', admin_only: false }]);
  await page.goto('/jobs');
  const nav = page.locator('#mc-navigation');
  await expect(nav.locator('a[href="/mc/brands"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/modules/demo"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/characters"]')).toHaveCount(0);
  await expect(nav.locator('a[href="/mc/published"]')).toHaveCount(0);
  await page.goto('/characters');
  await expect(page).toHaveURL(/\/mc$/);
  await expect(page.getByTestId('characters-page')).toHaveCount(0);
  await page.goto('/v3/published');
  await expect(page).toHaveURL(/\/mc$/);
});

test('без служби резервних копій пункту в меню немає, але пряме посилання пояснює причину', async ({ page }) => {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname;
    if (url.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', username: 'admin', role: 'admin' } });
    if (url.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    return route.fulfill({ json: route.request().method() === 'GET' ? [] : {} });
  });
  await activeModules(page, undefined, []);
  await page.goto('/settings?tab=backup');
  await expect(page.getByTestId('backup-module-missing')).toBeVisible({ timeout: 20000 });
  await expect(page.getByText('BACKUP_URL')).toHaveCount(0);
  await expect(page.locator('#mc-navigation a[href="/mc/settings?tab=backup"]')).toHaveCount(0);
});
