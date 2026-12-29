import { test, expect } from '@playwright/test';
import { activeModules } from './module-menu';

test('MC library: model plan, save, copy and bind separate templates', async ({page}) => {
  const entry = {id:'local-t2i',title:'Local image template',description:'Installed template',kind:'image',mode:'text_image',supported:true,tags:['Text to Image']};
  const workflows:any[] = [];
  let saved: any;
  let copy: any;
  let profile: any;
  await page.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if(path === '/api/session') return route.fulfill({json:{authenticated:true, username:'admin', user:'admin',role:'admin'}});
    if(path === '/api/status') return route.fulfill({json:{system:{state:'NORMAL'},version:'0'}});
    if(path === '/api/workflows-library') return route.fulfill({json:[entry]});
    if(path === '/api/workflows-library/local-t2i') return route.fulfill({json:{entry,workflow:{'1':{class_type:'Text',inputs:{text:'scene',width:512}}},
      models:{files:[{directory:'checkpoints',name:'model.safetensors',state:'ready',size:1024}],missing_bytes:0,free_bytes:2*1024**3},
      inputs:{text:[{node_id:'1',input:'text'}],image:[]}}});
    if(path === '/api/workflows-library/local-t2i/download') return route.fulfill({json:{status:'ready'}});
    if(path === '/api/workflows-library/local-t2i/save') {
      saved=req.postDataJSON(); workflows.push({type:'image',name:saved.name,path:'workflows/image/'+saved.name,valid:true,meta:{origin:'comfyui',verified:false}});
      return route.fulfill({json:{name:saved.name,valid:true}});
    }
    if(path === '/api/workflows-library/copy/image/local-t2i.json') {
      copy=req.postDataJSON();workflows.push({type:'image',name:copy.name,path:'workflows/image/'+copy.name,valid:true,meta:{origin:'comfyui',verified:false}});
      return route.fulfill({json:{name:copy.name,valid:true}});
    }
    if(path === '/api/workflows') return route.fulfill({json:[...workflows,{type:'video',name:'video.json',path:'workflows/video/video.json',valid:true}]});
    if(path.endsWith('/usage'))return route.fulfill({json:{jobs:[],characters:[],automatic:[]}});
    if(path === '/api/modules/characters/v1/characters/hero') {
      if(req.method() === 'PUT') {profile=req.postDataJSON();return route.fulfill({json:profile});}
      return route.fulfill({json:{id:'hero',name:'Hero',language:'uk',enabled:true,is_owner:true,owner_brand_id:'vertep',generation:{workflow:'workflows/image/demo.json'}}});
    }
    return route.fulfill({json:req.method()==='GET'?[]:{}});
  });
  await activeModules(page);
  await page.goto('/mc/workflows');
  await page.getByTestId('workflow-library-open').click();
  await page.getByTestId('workflow-library-search').fill('Local image');
  await page.getByTestId('workflow-library-card').click();
  await expect(page.getByTestId('workflow-model-files')).toContainText('model.safetensors');
  await page.getByTestId('workflow-library-save').click();
  await expect(page.getByTestId('workflow-library')).toHaveCount(0);
  expect(saved.text_input).toEqual({node_id:'1',input:'text'});
  await page.getByTestId('workflow-copy').first().click();
  await page.getByTestId('workflow-copy-save').click();
  await expect(page.getByTestId('workflows-table')).toContainText('local-t2i-copy.json');
  expect(copy.name).toBe('local-t2i-copy.json');
  await page.goto('/mc/characters/hero?brand=vertep');
  await page.getByTestId('character-workflow').selectOption('workflows/image/local-t2i-copy.json');
  await page.getByTestId('character-video-workflow').selectOption('workflows/video/video.json');
  await page.getByRole('button',{name:'Зберегти'}).first().click();
  await expect.poll(()=>profile?.generation?.image_workflow).toBe('workflows/image/local-t2i-copy.json');
  expect(profile.generation.video_workflow).toBe('workflows/video/video.json');
  expect(profile.generation.workflow).toBe('workflows/image/demo.json');
});
