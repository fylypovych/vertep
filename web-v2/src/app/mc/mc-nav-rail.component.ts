import { NgTemplateOutlet } from '@angular/common';
import { A11yModule } from '@angular/cdk/a11y';
import { Component, DestroyRef, computed, effect, inject, input, output, signal } from '@angular/core';
import { Router, RouterLink, RouterLinkActive } from '@angular/router';
import { SystemApiService } from '../core/api/system.api';
import { NavigationStateService } from '../core/services/navigation-state.service';
import { TPipe } from '../core/i18n/t.pipe';
import { PolicyService } from '../core/services/policy.service';
import { MC_SECTIONS } from './mc-settings-tabs';

/** CORE API major this panel build is written for (#504 AC3). */
const PANEL_API_MAJOR = 1;

type MediaView = 'files' | 'gallery' | 'library' | 'knowledge';
interface NavItem { label: string; path: string; adminOnly?: boolean; tab?: string; view?: MediaView; iconPath?: string; children?: NavItem[]; }

// Reuse Vertep's existing sidebar icon paths for the compact rail.
const MODULE_ICON = 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4';
const NAV_ICONS: Record<string, string> = {
  '/': 'M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z',
  '/jobs': 'M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2',
  '/queue': 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10',
  '/workflows': 'M12 6.25v11.5M6 12h12M6 12l5 5m0 0l5-5',
  '/workers': 'M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z',
  '/files': 'M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v10a2 2 0 01-2 2H5a2 2 0 01-2-2V7z',
  '/alerts': 'M18 8a6 6 0 00-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9m-8 12a2 2 0 004 0',
  '/profile': 'M20 21v-2a7 7 0 00-7-7h-2a7 7 0 00-7 7v2m13-14a5 5 0 11-10 0 5 5 0 0110 0z',
  '/logs': 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z',
  '/health': 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z',
  '/brands': 'M19 21V5a2 2 0 00-2-2H7a2 2 0 00-2 2v14m14 0v2a2 2 0 002 2h2M5 19h14M5 19l1.5-1.5M5 19l-1.5 1.5M12 12a3 3 0 100-6 3 3 0 000 6z',
  '/published': 'M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z',
  '/characters': 'M14.828 14.828a4 4 0 01-5.656 0M9 10h.01M15 10h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
};

@Component({
  selector: 'app-mc-nav-rail',
  standalone: true,
  imports: [NgTemplateOutlet, RouterLink, RouterLinkActive, TPipe, A11yModule],
  template: `
    @if (mobileOpen()) {
      <div class="fixed inset-0 z-40 bg-black/50 md:hidden" (click)="closeMobile.emit()"></div>
    } @else {
      <nav class="mc-mobile-bar fixed inset-x-0 bottom-0 z-30 md:hidden bg-card/95 backdrop-blur-lg border-t border-border"
           [attr.aria-label]="'Навігація' | t">
        <div class="flex h-14 items-stretch justify-around">
          @for (item of mobileItems(); track item.path) {
            <a [routerLink]="item.path" routerLinkActive="mc-mobile-active"
               [routerLinkActiveOptions]="{ paths: item.path === '/mc' ? 'exact' : 'subset', queryParams: 'ignored', fragment: 'ignored', matrixParams: 'ignored' }"
               ariaCurrentWhenActive="page"
               class="flex flex-1 min-w-0 flex-col items-center justify-center gap-0.5 px-1 text-[11px] text-muted-foreground">
              <svg class="size-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" [attr.d]="icon(item.path)" />
              </svg>
              <span class="max-w-full truncate">{{ item.label | t }}</span>
            </a>
          }
          <button type="button" class="flex flex-1 flex-col items-center justify-center gap-0.5 px-1 text-[11px] text-muted-foreground"
                  (click)="openMobile.emit()" data-testid="mc-mobile-menu-toggle"
                  aria-expanded="false" aria-controls="mc-navigation">
            <span class="text-xl leading-5" aria-hidden="true">⋯</span>
            {{ 'Меню' | t }}
          </button>
        </div>
      </nav>
    }
    <aside
      [class]="mobileOpen() ? 'fixed md:static inset-y-0 left-0 z-50 flex' : 'hidden md:flex'"
      [class.mc-nav-compact]="compact()"
      [cdkTrapFocus]="mobileOpen()"
      [attr.role]="mobileOpen() ? 'dialog' : null"
      [attr.aria-modal]="mobileOpen() ? 'true' : null"
      [attr.aria-label]="mobileOpen() ? ('Меню' | t) : null"
      (keydown.escape)="closeMobile.emit()"
      class="mc-nav-rail mc-sidebar w-[220px] max-w-[90vw] shrink-0 border-r border-border bg-card flex-col h-dvh">
      <div class="mc-nav-brand flex items-center justify-between gap-2 px-3 py-4">
        <a routerLink="/mc" class="flex items-center gap-2 text-sm font-semibold text-foreground"
           aria-label="Vertep" (click)="closeMobile.emit()">
          <span class="grid size-9 shrink-0 place-items-center rounded-lg bg-primary text-primary-foreground shadow-sm">
            <svg class="size-6" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                 stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3 4 12 21 21 4 M7.2 4 12 13 16.8 4 M3 4h4.2 M16.8 4H21" />
            </svg>
          </span>
          <span class="mc-nav-label min-w-0">
            <strong class="block tracking-widest text-sm font-bold leading-tight">VERTEP</strong>
            <span class="block mt-0.5 text-[10px] font-normal text-muted-foreground truncate">
              Mission Control
            </span>
          </span>
        </a>
        <button type="button" class="hidden md:grid size-7 place-items-center rounded-md text-muted-foreground hover:bg-accent"
                (click)="compactPreference.set(!compact())"
                [attr.aria-label]="(compact() ? 'Розгорнути меню' : 'Згорнути меню') | t"
                [attr.aria-expanded]="!compact()" aria-controls="mc-navigation">
          <span aria-hidden="true">{{ compact() ? '›' : '‹' }}</span>
        </button>
        <button id="mc-nav-close" type="button" class="md:hidden grid size-8 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
                (click)="closeMobile.emit()" [attr.aria-label]="'Закрити меню' | t">✕</button>
      </div>
      <nav id="mc-navigation" [attr.aria-label]="'Навігація' | t" class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden px-2 space-y-3 pb-3">
        @for (group of groups(); track group.label) {
          <section class="space-y-0.5">
            <h2 class="mc-nav-label">
              <button type="button" (click)="toggleGroup(group.label)"
                      [attr.aria-expanded]="!isCollapsed(group.label)"
                      class="flex w-full items-center justify-between gap-1 px-2 pt-2 pb-1 text-[11px] font-semibold tracking-wide uppercase text-muted-foreground hover:text-foreground">
                {{ group.label | t }}
                <span aria-hidden="true" class="transition-transform" [class.-rotate-90]="isCollapsed(group.label)">⌄</span>
              </button>
            </h2>
            @if (compact() || !isCollapsed(group.label)) {
            @for (item of group.items; track item.label) {
              @if (item.children) {
                <button type="button" (click)="toggleSection(item.label)"
                        [attr.aria-expanded]="!compact() && isSectionOpen(item.label)"
                        [attr.aria-label]="item.label | t" [title]="item.label | t"
                        class="mc-nav-link flex w-full min-h-9 items-center gap-2 px-2 py-1.5 rounded-lg text-sm text-left text-muted-foreground hover:text-foreground hover:bg-accent/50">
                  <svg class="size-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" [attr.d]="item.iconPath ?? icon(item.path)" />
                  </svg>
                  <span class="mc-nav-label flex-1 truncate">{{ item.label | t }}</span>
                  <span aria-hidden="true" class="mc-nav-label transition-transform" [class.-rotate-90]="!isSectionOpen(item.label)">⌄</span>
                </button>
                @if (!compact() && isSectionOpen(item.label)) {
                  @for (page of item.children; track page.label) {
                    <ng-container [ngTemplateOutlet]="navLink" [ngTemplateOutletContext]="{ $implicit: page, child: true }" />
                  }
                }
              } @else {
                <ng-container [ngTemplateOutlet]="navLink" [ngTemplateOutletContext]="{ $implicit: item, child: false }" />
              }
            }
            }
          </section>
        }
      </nav>
      @if (!profileMenuOpen()) {
      <div class="mx-2 border-t border-border pt-2">
        <a [routerLink]="profile.path" routerLinkActive="bg-accent text-accent-foreground"
           ariaCurrentWhenActive="page" [attr.aria-label]="profile.label | t" [title]="profile.label | t"
           (click)="closeMobile.emit()"
           class="mc-nav-link flex min-h-10 items-center gap-2 px-2 py-1.5 rounded-lg text-sm text-muted-foreground hover:bg-accent/50">
          <span class="grid size-8 shrink-0 place-items-center rounded-full bg-primary/10 text-primary">
            <svg class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" [attr.d]="icon(profile.path)" />
            </svg>
          </span>
          <span class="mc-nav-label min-w-0">
            <span class="block truncate text-xs font-semibold">{{ policy.userName() || (profile.label | t) }}</span>
            <span class="block truncate text-[10px] text-muted-foreground">{{ (isAdmin() ? 'Адміністратор' : 'Модератор') | t }}</span>
          </span>
        </a>
      </div>
      <button type="button" class="mc-nav-link flex items-center gap-2 mx-2 mb-2 px-2 py-1.5 rounded-md text-sm text-muted-foreground hover:bg-accent"
              [attr.aria-label]="'Вийти' | t" [title]="'Вийти' | t" (click)="logout()">
        <svg class="size-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"
                d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
        </svg>
        <span class="mc-nav-label">{{ 'Вийти' | t }}</span>
      </button>
      } @else {
        <div class="shrink-0 h-[4.75rem]" aria-hidden="true"></div>
      }
      <div class="mc-nav-label mx-2 mb-2 border-t border-border px-2 pt-2 text-xs text-muted-foreground overflow-hidden">
        <div class="truncate">Vertep v{{ runtimeVersion() || '...' }}</div>
        @if (panelVersion() && panelVersion() !== runtimeVersion()) {
          <div class="truncate" data-testid="panel-version" [attr.title]="panelCommit() || null">
            {{ 'Панель' | t }} v{{ panelVersion() }}@if (panelCommit()) { · {{ panelCommit()!.slice(0, 12) }} }
          </div>
        }
        @if (apiIncompatible()) {
          <div class="mt-1 whitespace-normal text-warning" data-testid="panel-incompatible">
            {{ 'Панель несумісна з цією версією CORE. Оновіть сторінку або панель.' | t }}
          </div>
        }
      </div>
    </aside>
    <ng-template #navLink let-item let-child="child">
      <a [routerLink]="item.path" [queryParams]="item.tab ? { tab: item.tab } : item.view ? { view: item.view } : null"
         [class.bg-accent]="isItemActive(item)" [class.text-accent-foreground]="isItemActive(item)"
         [attr.aria-current]="isItemActive(item) ? 'page' : null"
         [attr.aria-label]="item.label | t" [title]="item.label | t"
         (click)="closeMobile.emit()" [class.ml-6]="child" [attr.data-open]="!!item.children && isSectionOpen(item.label)"
         class="mc-nav-link flex min-h-9 items-center gap-2 px-2 py-1.5 rounded-lg text-sm text-muted-foreground hover:text-foreground hover:bg-accent/50 data-[open=true]:bg-accent">
        @if (!child) {
          <svg class="size-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" [attr.d]="item.iconPath ?? icon(item.path)" />
          </svg>
        }
        <span class="mc-nav-label truncate">{{ item.label | t }}</span>
      </a>
    </ng-template>
  `,
})
export class McNavRailComponent {
  private readonly destroyRef = inject(DestroyRef);
  private readonly navigation = inject(NavigationStateService);
  protected readonly policy = inject(PolicyService);
  private readonly router = inject(Router);
  private readonly systemApi = inject(SystemApiService);
  protected readonly isAdmin = computed(() => this.policy.userRole() === 'admin');
  protected readonly compactPreference = signal<boolean | null>(null);
  protected readonly compact = computed(() => {
    return !this.mobileOpen() && (this.compactPreference() ?? false);
  });
  protected readonly runtimeVersion = signal<string | null>(null);
  protected readonly panelVersion = signal<string | null>(null);
  protected readonly panelCommit = signal<string | null>(null);
  protected readonly apiIncompatible = signal(false);
  // Collapsed section labels survive reloads, like the original Mission Control rail.
  private readonly collapsedGroups = signal<string[]>(this.readCollapsedGroups());

  private readCollapsedGroups(): string[] {
    try {
      const value: unknown = JSON.parse(localStorage.getItem('mc-nav-collapsed') ?? '[]');
      return Array.isArray(value) ? value.filter((label): label is string => typeof label === 'string') : [];
    } catch {
      return [];
    }
  }
  // Menu sections keep independent state for the lifetime of the rail.
  private readonly sectionStates = signal(new Map<string, boolean>());

  protected isSectionOpen(label: string): boolean {
    return this.sectionStates().get(label) === true;
  }

  protected toggleSection(label: string): void {
    if (this.compact()) {
      // Expanding a section from the compact rail must expose all its pages,
      // not silently navigate to the first child.
      this.compactPreference.set(false);
      this.sectionStates.update(states => new Map(states).set(label, true));
      return;
    }
    this.sectionStates.update(states => new Map(states).set(label, states.get(label) !== true));
  }
  protected readonly profile: NavItem = { label: 'Профіль', path: '/mc/profile' };
  protected readonly mobileItems = computed(() => this.groups()[0].items.flatMap(item => item.children ?? [item]).filter(item => item.path !== '/mc/modules/publisher'));
  private readonly url = computed(() => { this.router.lastSuccessfulNavigation(); return this.router.url; });

  protected isItemActive(item: NavItem): boolean {
    const [path, query = ''] = this.url().split('#')[0].split('?');
    const params = new URLSearchParams(query);
    if (item.view) {
      const rawView = params.get('view');
      const view = ['gallery', 'library', 'knowledge'].includes(rawView ?? '') ? rawView : 'files';
      return path === item.path && view === item.view;
    }
    if (item.tab) return path === item.path && params.get('tab') === item.tab;
    if (item.path === '/mc' || item.path === '/mc/modules') return path === item.path;
    return path === item.path || path.startsWith(item.path + '/');
  }

  protected isCollapsed(label: string): boolean {
    return this.collapsedGroups().includes(label);
  }

  protected toggleGroup(label: string): void {
    const next = this.isCollapsed(label)
      ? this.collapsedGroups().filter(item => item !== label)
      : [...this.collapsedGroups(), label];
    this.collapsedGroups.set(next);
    try {
      localStorage.setItem('mc-nav-collapsed', JSON.stringify(next));
    } catch {
      // The control still works for this session when persistent storage is blocked.
    }
  }
  mobileOpen = input(false);
  profileMenuOpen = input(false);
  openMobile = output<void>();
  closeMobile = output<void>();
  logoutRequest = output<void>();

  constructor() {
    this.navigation.refreshModules().subscribe();
    this.navigation.refreshLab();
    this.navigation.refreshBackup();
    fetch('/ui-version.json', { cache: 'no-store' })
      .then((response) => (response.ok ? response.json() : null))
      .then((identity) => {
        this.panelVersion.set(identity?.version || null);
        this.panelCommit.set(identity?.commit_sha || null);
      })
      .catch(() => { this.panelVersion.set(null); });
    this.checkCore();
    const statusTimer = setInterval(() => { this.checkCore(); this.navigation.refreshAll(); }, 30_000);
    this.destroyRef.onDestroy(() => clearInterval(statusTimer));
    effect(() => {
      const current = this.groups().flatMap(group => group.items).find(item =>
        item.children?.some(page => this.isItemActive(page)));
      if (current) {
        this.sectionStates.update(states => states.has(current.label)
          ? states
          : new Map(states).set(current.label, true));
      }
    });
  }

  private checkCore(): void {
    this.systemApi.status().subscribe({
      next: (s) => {
        this.policy.applyStatus(s);
        this.runtimeVersion.set(s.version || null);
        this.apiIncompatible.set(s.api_major !== undefined && s.api_major !== PANEL_API_MAJOR);
      },
      error: () => { this.policy.applyStatusError(); this.runtimeVersion.set(null); },
    });
  }

  protected icon(path: string): string {
    return NAV_ICONS[path.slice(3) || '/'] ?? MODULE_ICON;
  }

  protected logout(): void {
    this.logoutRequest.emit();
  }

  protected readonly groups = computed(() => {
    const moduleItems = this.navigation.moduleItems()
      .filter(({ path }) => /^\/(characters|brands|published|modules\/[^/]+)$/.test(path))
      .map((item): NavItem => ({ label: item.label, path: '/mc' + item.path, adminOnly: item.admin_only }));
    const published = moduleItems.filter(item => item.path === '/mc/published' || item.path === '/mc/modules/publisher');
    const extensions = moduleItems.filter(item => item.path.startsWith('/mc/modules/') && item.path !== '/mc/modules/storyboard' && !published.includes(item));
    const sections = (group: 'system' | 'settings') => MC_SECTIONS.filter(section => section.group === group)
      .filter(section => !section.pages.some(page => page.id === 'backup') || this.navigation.backupAvailable())
      .flatMap(({ label, iconPath, pages }): NavItem[] => {
        const children = pages.map(page => ({ label: page.label, path: '/mc/settings', tab: page.id }));
        // Overview already sits under the Settings heading. Expose its pages
        // directly, instead of a duplicate second "Settings" section button.
        if (pages[0]?.id === 'overview') return children.map(page => ({ ...page, iconPath, adminOnly: true }));
        return [{ ...children[0], label, iconPath, adminOnly: true, children: children.length > 1 ? children : undefined }];
      });
    const groups: { label: string; items: NavItem[] }[] = [
      { label: 'Робота', items: [
        { label: 'Дашборд', path: '/mc' },
        { label: 'Завдання', path: '/mc/jobs', children: [
          { label: 'Усі завдання', path: '/mc/jobs' },
          { label: 'Дошка завдань', path: '/mc/production-board' },
          { label: 'Virtual Studio', path: '/mc/virtual-studio' },
          { label: 'Черга виконання', path: '/mc/queue' },
        ] },
        ...published,
      ] },
      { label: 'Контент', items: [
        ...moduleItems.filter(item => !published.includes(item) && !extensions.includes(item)),
        { label: 'Шаблони обробки', path: '/mc/workflows' },
        { label: 'Медіатека', path: '/mc/files', children: [
          { label: 'Файловий менеджер', path: '/mc/files', view: 'files' },
          { label: 'Галерея', path: '/mc/files', view: 'gallery' },
          { label: 'Бібліотека', path: '/mc/files', view: 'library' },
        ] },
        { label: 'Знання', path: '/mc/files', view: 'knowledge' },
      ] },
      { label: 'Система', items: [
        { label: 'Стан системи', path: '/mc/health' },
        { label: 'Вузли', path: '/mc/workers' },
        { label: 'Модулі', path: '/mc/modules' },
        ...extensions,
        ...sections('system'),
        { label: 'Лабораторія', path: '/mc/lab', adminOnly: true },
        { label: 'Алерти', path: '/mc/alerts' },
        { label: 'Логи', path: '/mc/logs' },
      ] },
      { label: 'Налаштування', items: sections('settings') },
    ];
    return groups.map(group => ({
      ...group,
      items: group.items.filter(item =>
        (!item.adminOnly || this.isAdmin()) &&
        (item.path !== '/mc/lab' || this.navigation.labConfigured())),
    })).filter(group => group.items.length > 0);
  });
}
