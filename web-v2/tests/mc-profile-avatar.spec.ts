import { expect, test } from '@playwright/test';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLuoAAAAASUVORK5CYII=', 'base64');

test('MC profile replaces its avatar, keeps it after reload, and reports upload errors', async ({ page }) => {
  let uploaded = false;
  let requests = 0;
  let reject = false;
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    switch (pathname) {
      case '/api/session': return route.fulfill({ json: { authenticated: true, user: 'operator', display_name: 'Avatar Fixture', role: 'moderator', brands: ['brand-a'] } });
      case '/api/status': return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      case '/api/setup': return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      case '/api/modules/navigation': return route.fulfill({ json: { items: [] } });
      case '/api/session/profile/avatar':
        if (route.request().method() === 'GET') return uploaded ? route.fulfill({ body: png, contentType: 'image/png' }) : route.fulfill({ status: 404 });
        requests++;
        expect(route.request().method()).toBe('PUT');
        expect(route.request().headers()['content-type']).toBe('image/png');
        expect(route.request().postDataBuffer()).toEqual(png);
        if (reject) return route.fulfill({ status: 422 });
        uploaded = true;
        return route.fulfill({ status: 204 });
      default: return route.fulfill({ json: [] });
    }
  });
  const image = page.getByTestId('v3-profile-avatar-img');
  const input = page.getByTestId('profile-avatar-file');
  const file = { name: 'avatar.png', mimeType: 'image/png', buffer: png };
  await page.goto('/mc/profile');
  await expect(page.getByTestId('v3-profile-avatar-initials')).toBeVisible();
  await input.setInputFiles(file);
  await expect(image).toHaveAttribute('src', /avatar\?v=1$/);
  await expect(image).toHaveJSProperty('naturalWidth', 1);
  await page.reload();
  await expect(image).toHaveJSProperty('naturalWidth', 1);
  reject = true;
  await input.setInputFiles(file);
  await expect(page.getByTestId('profile-avatar-error')).toBeVisible();
  await expect(image).toHaveJSProperty('naturalWidth', 1);
  expect(requests).toBe(2);
});
