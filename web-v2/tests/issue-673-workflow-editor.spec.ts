import { expect, Page, test } from '@playwright/test';

const link = (name: string, type: string, required = true) => ({ name, type, link: true, required });
const steps = [
  { name: 'CheckpointLoaderSimple', title: 'Load Checkpoint', category: 'loaders', outputs: ['MODEL', 'CLIP', 'VAE'],
    inputs: [{ name: 'ckpt_name', type: 'COMBO', link: false, required: true, default: 'a.safetensors', choices: ['a.safetensors'] }] },
  { name: 'KSampler', title: 'KSampler', category: 'sampling', outputs: ['LATENT'],
    inputs: [link('model', 'MODEL'), { name: 'steps', type: 'INT', link: false, required: true, default: 20 }] },
  { name: 'VAEDecode', title: 'VAE Decode', category: 'latent', outputs: ['IMAGE'], inputs: [link('samples', 'LATENT'), link('vae', 'VAE')] },
];
const validation = { valid: true, errors: [], warnings: [], schema: { node_count: 1, node_types: [], has_placeholders: [] } };

async function open(page: Page, catalog: unknown = steps) {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/workflows-library/steps') return catalog ? route.fulfill({ json: catalog }) : route.fulfill({ status: 503, json: { detail: 'Installed ComfyUI is unavailable' } });
    if (path === '/api/workflows/validate') return route.fulfill({ json: validation });
    return route.fulfill({ json: route.request().method() === 'PUT' ? {} : [] });
  });
  await page.goto('/mc/workflows');
  await page.getByTestId('create-workflow-button').click();
}

async function drag(page: Page, from: { x: number; y: number }, to: { x: number; y: number }) {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 3 });
  await page.mouse.move(to.x, to.y, { steps: 3 });
  await page.mouse.up();
}
const center = async (page: Page, selector: string) => {
  const box = (await page.locator(selector).boundingBox())!;
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
};

test('steps are added, connected with the mouse, moved and saved in the ComfyUI format', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await open(page);
  const palette = page.getByTestId('workflow-palette-step');
  await expect(palette).toHaveCount(3);
  await palette.nth(0).click();
  await palette.nth(1).click();
  const graph = page.getByTestId('workflow-graph');
  await expect(graph.locator('svg g')).toHaveCount(2);

  // A wrong type is refused, the right one is connected.
  await drag(page, await center(page, '[data-node="1"][data-output="1"]'), await center(page, '[data-node="2"][data-input="model"]'));
  await expect(graph.getByRole('alert')).toContainText('різні типи даних');
  await expect(graph.locator('svg path')).toHaveCount(0);

  await page.getByTestId('workflow-name-input').fill('mine.json');
  await page.getByRole('button', { name: 'Зберегти', exact: true }).click();
  await expect(page.getByText('Не з’єднано обов’язкові входи: 2 · model')).toBeVisible();

  await drag(page, await center(page, '[data-node="1"][data-output="0"]'), await center(page, '[data-node="2"][data-input="model"]'));
  await expect(graph.locator('svg path')).toHaveCount(1);

  const step = (await page.locator('[data-step="2"] rect').boundingBox())!;
  await drag(page, { x: step.x + 90, y: step.y + 15 }, { x: step.x + 130, y: step.y + 65 });
  await expect(graph.locator('svg path')).toHaveCount(1);

  const [request] = await Promise.all([
    page.waitForRequest(item => item.method() === 'PUT' && item.url().includes('/api/workflows/image/mine.json')),
    page.getByRole('button', { name: 'Зберегти', exact: true }).click(),
  ]);
  const saved = request.postDataJSON();
  expect(saved['1']).toMatchObject({ class_type: 'CheckpointLoaderSimple', inputs: { ckpt_name: 'a.safetensors' } });
  expect(saved['2'].inputs).toEqual({ steps: 20, model: ['1', 0] });
  expect(saved['2']._meta.position).toHaveLength(2);
});

test('connections work from lists on a phone and removing a step clears them', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  const palette = page.getByTestId('workflow-palette-step');
  await palette.nth(0).click();
  await palette.nth(2).click();
  const graph = page.getByTestId('workflow-graph');
  const vae = page.getByTestId('workflow-link-vae');
  await expect(vae.locator('option')).toHaveCount(2);
  await vae.selectOption('1:2');
  await expect(graph.locator('svg path')).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByTestId('workflow-node-list').getByRole('button', { name: /^1 · / }).click();
  await page.getByTestId('workflow-remove-step').click();
  await expect(graph.locator('svg g')).toHaveCount(1);
  await expect(graph.locator('svg path')).toHaveCount(0);
});

test('without ComfyUI the palette is absent and the reason is shown', async ({ page }) => {
  await open(page, null);
  await expect(page.getByTestId('workflow-graph')).toContainText('ComfyUI недоступний');
  await expect(page.getByTestId('workflow-palette')).toHaveCount(0);
});

test('issue 689: usage checks avoid unbounded fan-out and display dependency failure', async ({page}) => {
  let active=0, peak=0, completed=0;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if(path === '/api/session') return route.fulfill({ json: { authenticated:true, user:'admin', role:'admin' } });
    if(path === '/api/setup') return route.fulfill({ json: { configured:true } });
    if(path === '/api/status') return route.fulfill({ json: { system: { state:'NORMAL' } } });
    if(path === '/api/modules/navigation') return route.fulfill({ json:{items:[]} });
    if(path === '/api/workflows') return route.fulfill({ json:['a','b','c','d'].map(name=>({
      type:'image', name:name+'.json', path:'workflows/image/'+name+'.json', valid:true
    })) });
    if(path.endsWith('/usage')) {
      active++; peak=Math.max(peak,active);
      await new Promise(resolve=>setTimeout(resolve,150));
      active--; completed++;
      if(path.includes('/b.json/')) return route.fulfill({status:503,json:{detail:'Characters module is unavailable'}});
      return route.fulfill({json:{jobs:[],characters:[{character_id:'hero',field:'image_workflow'}],automatic:[]}});
    }
    return route.fulfill({json:[]});
  });
  await page.goto('/mc/workflows');
  await expect(page.getByTestId('workflows-table')).toContainText('Не вдалося перевірити залежності');
  await expect(page.getByTestId('workflows-table')).toContainText('персонаж: hero');
  expect(completed).toBe(4);
  expect(peak).toBeLessThanOrEqual(2);
});
