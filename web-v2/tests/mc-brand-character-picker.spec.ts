import { expect, test } from '@playwright/test';

test('MC brand adds a visible existing character to its roster and unlinks it from both screens without changing ownership', async ({ page }) => {
  let brand = { id: 'target', name: 'Target Brand', enabled: true, publication_policy: 'automatic', publishing: { enabled: true },
    metadata: { watermark: '/example.png', character_roster_ids: ['already-pinned'] } };
  let updates = 0;
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    switch (pathname) {
      case '/api/session': return route.fulfill({ json: { authenticated: true, user: 'operator', role: 'admin' } });
      case '/api/status': return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      case '/api/setup': return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      case '/api/modules/navigation': return route.fulfill({ json: { items: [{ path: '/brands', label: 'Бренди' }, { path: '/characters', label: 'Персонажі' }] } });
      case '/api/settings/users': return route.fulfill({ json: { users: [] } });
      case '/api/brands': return route.fulfill({ json: [brand] });
      case '/api/brands/target':
        expect(route.request().method()).toBe('PUT');
        const body = route.request().postDataJSON();
        expect(body).toEqual({ ...brand, metadata: {
          watermark: '/example.png',
          character_roster_ids: updates % 2 === 0 ? ['already-pinned', 'candidate'] : ['already-pinned'],
        } });
        brand = { ...brand, ...body };
        updates++;
        return route.fulfill({ json: brand });
      case '/api/modules/characters/v1/characters': return route.fulfill({ json: [
        { id: 'owner', name: 'Owned Character', owner_brand_id: 'target' },
        { id: 'already-pinned', name: 'Pinned Character', owner_brand_id: 'other' },
        { id: 'candidate', name: 'Existing Character', owner_brand_id: 'other' },
      ] });
      case '/api/modules/characters/v1/characters/candidate':
      case '/api/characters/candidate':
        expect(route.request().method()).toBe('GET');
        return route.fulfill({ json: { id: 'candidate', name: 'Existing Character', owner_brand_id: 'other' } });
      default: return route.fulfill({ json: [] });
    }
  });
  await page.goto('/mc/brands');
  await expect(page.getByTestId('brand-new-character-target')).toHaveAttribute('href', '/mc/characters/new?brand=target');
  await page.getByTestId('brand-add-character-target').click();
  const picker = page.getByTestId('brand-character-picker-target');
  await expect(picker.locator('option')).toHaveCount(2);
  await picker.selectOption('candidate');
  await page.getByTestId('brand-confirm-character-target').click();
  await expect(page.getByTestId('brand-characters-target')).toContainText('Existing Character');
  expect(updates).toBe(1);
  await page.reload();
  await expect(page.getByTestId('brand-characters-target')).toContainText('Existing Character');
  await expect(page.getByTestId('roster-unlink-owner')).toHaveCount(0);
  await page.getByTestId('roster-unlink-candidate').click();
  await expect(page.getByTestId('brand-characters-target')).not.toContainText('Existing Character');
  await expect(page.getByTestId('brand-characters-target')).toContainText('Owned Character');

  await page.goto('/mc/characters/candidate');
  await expect(page.getByTestId('character-brand')).toHaveValue('other');
  await expect(page.getByTestId('character-brand')).toBeDisabled();
  await page.getByTestId('character-brand-picker').selectOption('target');
  await page.getByTestId('character-link-brand').click();
  await expect(page.getByTestId('character-brand-roster').getByRole('link', { name: 'Target Brand' })).toBeVisible();
  await page.reload();
  await expect(page.getByTestId('character-brand-roster').getByRole('link', { name: 'Target Brand' })).toBeVisible();
  await page.getByTestId('character-unlink-brand-target').click();
  await expect(page.getByTestId('character-unlink-brand-target')).toHaveCount(0);
  await expect(page.getByTestId('character-brand')).toHaveValue('other');
  expect(updates).toBe(4);
});
