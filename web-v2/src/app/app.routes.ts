import { modulePageGuard } from './core/module-page.guard';
import { legacyRouteRedirect } from './core/legacy-route-redirect';
import { Routes } from '@angular/router';
import { AuthGuard } from './core/auth.guard';
import { AdminGuard } from './core/admin.guard';
import { UnsavedGuardService } from './core/services/unsaved-guard.service';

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
    path: 'mc',
    canActivateChild: [AuthGuard],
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
      { path: 'storyboard', redirectTo: legacyRouteRedirect, pathMatch: 'full' },
      { path: 'workflows', loadComponent: () => import('./mc/pages/mc-workflows.component').then(m => m.McWorkflowsComponent), title: 'Шаблони обробки' },
      { path: 'modules', loadComponent: () => import('./mc/pages/mc-modules.component').then(m => m.McModulesComponent), title: 'Модулі' },
      { path: 'modules/:moduleId', loadComponent: () => import('./mc/pages/mc-module-extension.component').then(m => m.McModuleExtensionComponent), title: 'Модуль' },
      { path: 'logs', loadComponent: () => import('./mc/pages/mc-logs.component').then(m => m.McLogsComponent), title: 'Логи' },
      { path: 'alerts', loadComponent: () => import('./alerts/alerts.component').then(m => m.AlertsComponent), title: 'Алерти' },
      { path: 'health', loadComponent: () => import('./mc/pages/mc-health.component').then(m => m.McHealthComponent), title: 'Стан системи' },
      { path: 'lab', canActivate: [AdminGuard], loadComponent: () => import('./mc/pages/mc-lab.component').then(m => m.McLabComponent), title: 'Лабораторія' },
      { path: 'settings', canActivate: [AdminGuard], loadComponent: () => import('./mc/pages/mc-settings.component').then(m => m.McSettingsComponent), title: 'Налаштування' },
      { path: 'profile', loadComponent: () => import('./mc/pages/mc-profile.component').then(m => m.McProfileComponent), title: 'Профіль' },
    ],
  },
  // The only non-MC routes that instantiate components are the public login and
  // setup screens. Old roots and V3 URLs are compatibility redirects, not layouts.
  { path: '', pathMatch: 'full', redirectTo: legacyRouteRedirect },
  { path: '**', redirectTo: legacyRouteRedirect },
];
