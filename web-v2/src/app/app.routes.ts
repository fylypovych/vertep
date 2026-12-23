import { modulePageGuard } from './core/module-page.guard';
import { uiVersionGuard } from './core/ui-version.guard';
import { Routes } from '@angular/router';
import { LayoutComponent } from './layout/layout.component';
import { AuthGuard } from './core/auth.guard';
import { AdminGuard } from './core/admin.guard';
import { UnsavedGuardService } from './core/services/unsaved-guard.service';
import { RouteMetadata } from './core/models';

export const routes: Routes = [
  {
    path: 'login',
    loadComponent: () => import('./login/login.component').then(m => m.LoginComponent),
    data: { metadata: { title: 'Увійти', icon: 'login-icon' } }
  },
  {
    path: 'setup',
    loadComponent: () => import('./setup/setup.component').then(m => m.SetupComponent),
    data: { metadata: { title: 'Налаштування', icon: 'setup-icon' } }
  },
  {
    path: 'v3',
    canActivateChild: [AuthGuard],
    loadChildren: () => import('./v3/v3.routes').then(m => m.V3_ROUTES),
  },
  {
    path: 'mc',
    canActivate: [AuthGuard],
    loadComponent: () => import('./mc/layout/mc-layout.component').then(m => m.McLayoutComponent),
    children: [
      { path: '', loadComponent: () => import('./mc/pages/mc-dashboard.component').then(m => m.McDashboardComponent), title: 'Дашборд' },
      { path: 'files', loadComponent: () => import('./mc/pages/file-manager.component').then(m => m.FileManagerComponent), title: 'Файловий менеджер' },
      { path: 'virtual-studio', loadComponent: () => import('./mc/pages/virtual-studio.component').then(m => m.VirtualStudioComponent), title: 'Virtual Studio' },
      { path: 'production-board', loadComponent: () => import('./mc/pages/production-board.component').then(m => m.ProductionBoardComponent), title: 'Дошка завдань · Production' },
      { path: 'jobs', loadComponent: () => import('./mc/pages/mc-jobs.component').then(m => m.McJobsComponent), title: 'Завдання' },
      { path: 'jobs/:id', loadComponent: () => import('./mc/pages/mc-job-detail.component').then(m => m.McJobDetailComponent), title: 'Завдання' },
      { path: 'queue', loadComponent: () => import('./mc/pages/mc-queue.component').then(m => m.McQueueComponent), title: 'Черга виконання' },
      { path: 'published', canActivate: [modulePageGuard], loadComponent: () => import('./mc/pages/mc-published.component').then(m => m.McPublishedComponent), title: 'Опубліковане' },
      { path: 'workers', loadComponent: () => import('./mc/pages/mc-workers.component').then(m => m.McWorkersComponent), title: 'Вузли' },
      { path: 'workers/:id', loadComponent: () => import('./mc/pages/mc-worker-detail.component').then(m => m.McWorkerDetailComponent), title: 'Вузол' },
      { path: 'characters', canActivate: [modulePageGuard], loadComponent: () => import('./mc/pages/mc-characters.component').then(m => m.McCharactersComponent), title: 'Персонажі' },
      { path: 'characters/:id', canActivate: [modulePageGuard], loadComponent: () => import('./mc/pages/mc-character-detail.component').then(m => m.McCharacterDetailComponent), title: 'Персонаж', canDeactivate: [UnsavedGuardService] },
      { path: 'brands', canActivate: [modulePageGuard], loadComponent: () => import('./mc/pages/mc-brands.component').then(m => m.McBrandsComponent), title: 'Бренди' },
      { path: 'storyboard', redirectTo: 'modules/storyboard', pathMatch: 'full' },
      { path: 'workflows', loadComponent: () => import('./mc/pages/mc-workflows.component').then(m => m.McWorkflowsComponent), title: 'Шаблони обробки' },
      { path: 'modules', loadComponent: () => import('./mc/pages/mc-modules.component').then(m => m.McModulesComponent), title: 'Модулі' },
      { path: 'modules/:moduleId', loadComponent: () => import('./mc/pages/mc-module-extension.component').then(m => m.McModuleExtensionComponent), title: 'Модуль' },
      { path: 'logs', loadComponent: () => import('./mc/pages/mc-logs.component').then(m => m.McLogsComponent), title: 'Логи' },
      { path: 'alerts', redirectTo: 'logs', pathMatch: 'full' },
      { path: 'health', loadComponent: () => import('./mc/pages/mc-health.component').then(m => m.McHealthComponent), title: 'Стан системи' },
      { path: 'lab', canActivate: [AdminGuard], loadComponent: () => import('./mc/pages/mc-lab.component').then(m => m.McLabComponent), title: 'Лабораторія' },
      { path: 'settings', canActivate: [AdminGuard], loadComponent: () => import('./mc/pages/mc-settings.component').then(m => m.McSettingsComponent), title: 'Налаштування' },
      { path: 'profile', loadComponent: () => import('./mc/pages/mc-profile.component').then(m => m.McProfileComponent), title: 'Профіль' },
    ],
  },
  {
    path: '',
    component: LayoutComponent,
    canActivate: [uiVersionGuard],
    canActivateChild: [AuthGuard],
    children: [
      { path: 'files', loadComponent: () => import('./mc/pages/file-manager.component').then(m => m.FileManagerComponent), title: 'Файловий менеджер', data: { metadata: { title: 'Файловий менеджер' } } },
      { path: '', loadComponent: () => import('./dashboard/dashboard.component').then(m => m.DashboardComponent), title: 'Дашборд', data: { metadata: { title: 'Дашборд', icon: 'dashboard-icon' } } },
      { path: 'jobs', loadComponent: () => import('./jobs/jobs.component').then(m => m.JobsComponent), title: 'Завдання', data: { metadata: { title: 'Завдання', icon: 'jobs-icon' } } },
      { path: 'queue', loadComponent: () => import('./jobs/jobs.component').then(m => m.JobsComponent), title: 'Черга виконання', data: { metadata: { title: 'Черга виконання', icon: 'queue-icon', queryParams: { tab: 'queue' } } } },
      { path: 'jobs/:id', loadComponent: () => import('./jobs/job-detail.component').then(m => m.JobDetailComponent), title: 'Завдання', data: { metadata: { title: 'Завдання' } } },
      { path: 'published', canActivate: [modulePageGuard], loadComponent: () => import('./published/published.component').then(m => m.PublishedComponent), title: 'Опубліковане', data: { metadata: { title: 'Опубліковане', icon: 'published-icon' } } },
      { path: 'workers', loadComponent: () => import('./workers/workers.component').then(m => m.WorkersComponent), title: 'Вузли', data: { metadata: { title: 'Вузли', icon: 'workers-icon' } } },
      { path: 'workers/:id', loadComponent: () => import('./worker-detail/worker-detail.component').then(m => m.WorkerDetailComponent), title: 'Вузол', data: { metadata: { title: 'Вузол' } } },
      { path: 'characters', canActivate: [modulePageGuard], loadComponent: () => import('./characters/characters.component').then(m => m.CharactersComponent), title: 'Персонажі', data: { metadata: { title: 'Персонажі', icon: 'characters-icon' } } },
      { path: 'characters/:id', canActivate: [modulePageGuard], loadComponent: () => import('./v3/pages/v3-character-detail.component').then(m => m.V3CharacterDetailComponent), title: 'Персонаж', data: { metadata: { title: 'Персонаж' } }, canDeactivate: [UnsavedGuardService] },
      { path: 'workflows', loadComponent: () => import('./workflows/workflows.component').then(m => m.WorkflowsComponent), title: 'Шаблони обробки', data: { metadata: { title: 'Шаблони обробки', icon: 'workflows-icon' } } },
      { path: 'brands', canActivate: [modulePageGuard], loadComponent: () => import('./brands/brands.component').then(m => m.BrandsComponent), title: 'Бренди', data: { metadata: { title: 'Бренди', icon: 'brands-icon' } } },
      { path: 'operations', redirectTo: 'logs', pathMatch: 'full' },
      { path: 'alerts', redirectTo: 'logs', pathMatch: 'full' },
      { path: 'logs', loadComponent: () => import('./logs/logs.component').then(m => m.LogsComponent), title: 'Логи', data: { metadata: { title: 'Логи', icon: 'logs-icon' } } },
      { path: 'health', loadComponent: () => import('./health/health.component').then(m => m.HealthComponent), title: 'Стан системи', data: { metadata: { title: 'Стан системи', icon: 'health-icon' } } },
      { path: 'lab', loadComponent: () => import('./lab/lab-entry.component').then(m => m.LabEntryComponent), title: 'Лабораторія', data: { metadata: { title: 'Лабораторія', icon: 'health-icon', adminOnly: true } }, canActivate: [AdminGuard] },
      { path: 'settings', loadComponent: () => import('./settings/settings.component').then(m => m.SettingsComponent), title: 'Налаштування', data: { metadata: { title: 'Налаштування', icon: 'settings-icon', adminOnly: true } }, canActivate: [AdminGuard] },
      { path: 'modules', loadComponent: () => import('./modules/module-management.component').then(m => m.ModuleManagementComponent), title: 'Модулі', data: { metadata: { title: 'Модулі', icon: 'workers-icon' } } },
      { path: 'modules/:moduleId', loadComponent: () => import('./modules/module-extension.component').then(m => m.ModuleExtensionComponent), title: 'Модуль', data: { metadata: { title: 'Модуль' } } },
      { path: 'profile', loadComponent: () => import('./v3/pages/v3-profile.component').then(m => m.V3ProfileComponent), title: 'Профіль', data: { metadata: { title: 'Профіль', icon: 'profile-icon' } } },
    ],
  },
  { path: '**', redirectTo: '' },
];
