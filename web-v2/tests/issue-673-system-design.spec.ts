import { expect, test } from '@playwright/test';

test('infrastructure cards and filters reflect worker API data, no synthetic resources', async ({page}) => {
  const workers = [
    {node_id:'core',node_name:'Core worker',is_core_local:true,status:'ONLINE',capabilities:[],cpu_load:25},
    {node_id:'gpu',node_name:'GPU worker',is_core_local:false,status:'BUSY',capabilities:['image_generation'],cpu_load:75,gpu_load:50,vram_mb:10000,free_vram_mb:2500},
    {node_id:'off',node_name:'Offline worker',is_core_local:false,status:'OFFLINE',capabilities:[]},
  ];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if(path.endsWith('/session')) return route.fulfill({ json:{authenticated:true,user:'admin',role:'admin'} });
    if(path.endsWith('/status')) return route.fulfill({ json:{system:{state:'NORMAL'}} });
    if(path === '/api/workers') return route.fulfill({json:workers});
    if(path.endsWith('/health')) return route.fulfill({json:{status:'HEALTHY',service:'core',jobs:0,checks:{}}});
    if(path.endsWith('/health/history')) return route.fulfill({json:{history:[]}});
    return route.fulfill({json:[]});
  });
  await page.goto('/mc/workers');
  await expect(page.getByTestId('worker-summary')).toContainText('3');
  await expect(page.getByTestId('worker-summary')).toContainText('2');
  await expect(page.getByTestId('worker-summary')).toContainText('1');
  const catalog=page.getByTestId('workers-table');
  await page.getByRole('button',{name:'Потребують уваги',exact:true}).click();
  await expect(catalog.getByText('Offline worker')).toBeVisible();
  await expect(catalog.getByText('GPU worker')).toHaveCount(0);
  await page.goto('/mc/health');
  const resources=page.getByTestId('health-worker-resources');
  await expect(resources).toContainText('50%');
  await expect(resources).toContainText('75%');
  await expect(resources).toContainText('Offline worker');
});

test('settings directory searches and navigates to actual status API screen', async ({page})=>{
  await page.route('**/api/**', route => {
    const path=new URL(route.request().url()).pathname;
    if(path.endsWith('/session')) return route.fulfill({json:{authenticated:true,user:'admin',role:'admin'}});
    if(path.endsWith('/status')) return route.fulfill({json:{system:{state:'NORMAL'},version:'test-system-1',core:'OK',postgres:'OFFLINE',redis:'OK',providers:{llm:{backend:'ollama',configured:true}}}});
    return route.fulfill({json:[]});
  });
  await page.goto('/mc/settings?tab=overview');
  await page.locator('#settings-category-search').fill('system-info');
  const categories=page.getByTestId('settings-categories');
  await expect(categories.getByRole('link')).toHaveCount(1);
  await categories.getByRole('link').click();
  await expect(page).toHaveURL(/tab=system-info/);
  await expect(page.getByTestId('system-info')).toContainText('test-system-1');
  await expect(page.getByTestId('system-info')).toContainText('OFFLINE');
  await expect(page.getByTestId('backend-row-llm')).toContainText('ollama');
});
