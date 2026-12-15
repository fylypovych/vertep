import { expect, test } from '@playwright/test';

for (const width of [1280, 390]) {
  for (const theme of ['void', 'light']) {
    test(`MC Published, Workflows, Profile and LAB entry: ${theme} ${width}px`, async ({page}) => {
      await page.setViewportSize({width, height: 900});
      await page.addInitScript(theme => {
        localStorage.setItem('vertep_ui_version', 'mc');
        localStorage.setItem('vertep_mc_theme', theme);
      }, theme);
      let role = 'moderator';
      let labCalls = 0;
      await page.route('**/api/**', route => {
        const path = new URL(route.request().url()).pathname;
        let json: unknown = [];
        if (path.endsWith('/session')) json = {authenticated: true, user: 'fixture', display_name: 'Тестовий профіль', role, brands: ['fixture'], password_policy: {min_length: 13}};
        else if (path.endsWith('/status')) json = {system: {state: 'NORMAL'}};
        else if (path.endsWith('/modules/navigation')) json = {items: [{path:'/published',label:'Опубліковане',admin_only:false}]};
        else if (path.endsWith('/workflows')) json = [{kind:'image',name:'fixture.json',path:'image/fixture.json',valid:true}];
        else if (path.endsWith('/jobs')) json = [{job_id:'2026-001234',topic:'Демонстраційна публікація',status:'PUBLISHED',published_to:['youtube'], publication_results:{youtube:{status:'PUBLISHED'}}}];
        else if (path.endsWith('/brands')) json = [{id:'fixture',name:'Тестовий бренд'}];
        else if (path.endsWith('/lab/frame')) { labCalls++; json = {url: null}; }
        return route.fulfill({json});
      });
      const snapshot = async (screen: string) => {
        const directory = process.env['VERTEP_610_SCREENSHOT_DIR'];
        if (!directory) return;
        await page.screenshot({path: `${directory}/ver62-${screen}-${theme}-${width}.png`,animations:'disabled'});
      };
      await page.goto('/mc/published');
      const published = page.locator('app-mc-published');
      await expect(published.getByText('Демонстраційна публікація')).toBeVisible();
      await expect(published.getByRole('link', {name:'Відкрити завдання'})).toHaveAttribute('href','/mc/jobs/2026-001234');
      await expect(page.locator('app-published')).toHaveCount(0);
      await snapshot('published');
      await page.goto('/mc/workflows');
      const workflows = page.locator('app-mc-workflows');
      await expect(workflows.getByText('fixture.json')).toBeVisible();
      await expect(workflows.getByTestId('create-workflow-button')).toBeDisabled();
      await expect(page.locator('app-workflows')).toHaveCount(0);
      await snapshot('workflows');
      await page.goto('/mc/profile');
      const profile = page.locator('app-mc-profile');
      await expect(profile.getByTestId('profile-login')).toHaveValue('fixture');
      await expect(profile.getByTestId('password-policy-hint')).toContainText('13');
      await expect(page.locator('app-v3-profile')).toHaveCount(0);
      await snapshot('profile');
      await page.goto('/mc/lab');
      await expect(page.getByTestId('lab-entry')).toHaveCount(0);
      expect(labCalls).toBe(0);
      role = 'admin';
      await page.goto('/mc/lab');
      await expect(page.locator('app-mc-lab').getByTestId('lab-entry-missing')).toBeVisible();
      await expect(page.getByTestId('lab-frame')).toHaveCount(0);
      expect(labCalls).toBe(1);
      await snapshot('lab-entry');
    });
  }
}
