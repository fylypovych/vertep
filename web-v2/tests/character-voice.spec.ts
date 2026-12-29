import { activeModules } from './module-menu';
import { test, expect } from '@playwright/test';

const hero = '/api/modules/characters/v1/characters/hero';

test('стать персонажа вмикає автоматичний голос і показує лише відповідні голоси', async ({ page }) => {
  let saved: any;
  await page.route('**/api/**', async (route: any) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL', reason: null }, version: '0' } });
    if (path === '/api/models/voices') return route.fulfill({ json: { default_voice: 'default', speed_range: { min: 80, max: 450 }, voices: [
      { id: 'holos-24', name: 'Чоловічий 24', gender: 'male' }, { id: 'uk-mykyta', name: 'Микита', gender: 'male' }, { id: 'uk-lada', name: 'Лада', gender: 'female' }, { id: 'en-us', name: 'English' }] } });
    if (path === hero && request.method() === 'PUT') {
      saved = JSON.parse(request.postData());
      return route.fulfill({ json: { ...saved, voice: { ...saved.voice, voice: 'holos-24' } } });
    }
    if (path === hero) return route.fulfill({ json: { id: 'hero', name: 'Панасій', language: 'uk', enabled: true, is_owner: true, owner_brand_id: 'vertep', voice: { provider: 'none', voice: '' } } });
    return route.fulfill({ json: request.method() === 'GET' ? [] : {} });
  });
  await activeModules(page);
  await page.goto('/mc/characters/hero?brand=vertep');
  const voice = page.getByTestId('character-voice');
  await expect(voice.locator('option')).toHaveText(['Не вибрано', 'Чоловічий 24', 'Микита', 'Лада']);
  await page.getByTestId('character-gender').selectOption('male');
  await expect(voice.locator('option')).toHaveText(['Автоматично за статтю', 'Чоловічий 24', 'Микита']);
  await voice.scrollIntoViewIfNeeded();
  if (process.env['SHOT']) await page.screenshot({ path: process.env['SHOT'] });
  await page.getByRole('button', { name: 'Зберегти' }).first().click();
  await expect(voice).toHaveValue('holos-24');
  expect(saved.voice).toMatchObject({ gender: 'male', provider: 'holos', voice: '' });
  await voice.selectOption('uk-mykyta');
  await page.getByRole('button', { name: 'Зберегти' }).first().click();
  await expect.poll(() => saved.voice).toMatchObject({ gender: 'male', provider: 'piper', voice: 'uk-mykyta' });
});
