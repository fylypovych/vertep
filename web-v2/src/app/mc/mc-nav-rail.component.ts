import { Component, computed, inject, input, output, signal } from '@angular/core';
import { Router, RouterLink, RouterLinkActive } from '@angular/router';
import { AuthApiService } from '../core/api/auth.api';
import { NavigationStateService } from '../core/services/navigation-state.service';
import { TPipe } from '../core/i18n/t.pipe';
import { PolicyService } from '../core/services/policy.service';
import { UiVersionService } from '../core/services/ui-version.service';

interface NavItem { label: string; path: string; adminOnly?: boolean; }

// Reuse Vertep's existing sidebar icon paths for the compact rail.
const MODULE_ICON = 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4';
const NAV_ICONS: Record<string, string> = {
  '/': 'M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z',
  '/jobs': 'M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2',
  '/queue': 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10',
  '/workflows': 'M12 6.25v11.5M6 12h12M6 12l5 5m0 0l5-5',
  '/workers': 'M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z',
  '/logs': 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z',
  '/health': 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z',
  '/brands': 'M19 21V5a2 2 0 00-2-2H7a2 2 0 00-2 2v14m14 0v2a2 2 0 002 2h2M5 19h14M5 19l1.5-1.5M5 19l-1.5 1.5M12 12a3 3 0 100-6 3 3 0 000 6z',
  '/published': 'M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z',
  '/characters': 'M14.828 14.828a4 4 0 01-5.656 0M9 10h.01M15 10h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
};

@Component({
  selector: 'app-mc-nav-rail',
  standalone: true,
  imports: [RouterLink, RouterLinkActive, TPipe],
  template: `
    @if (mobileOpen()) {
      <div class="fixed inset-0 z-40 bg-black/50 md:hidden" (click)="closeMobile.emit()"></div>
    } @else {
      <nav class="mc-mobile-bar fixed inset-x-0 bottom-0 z-30 md:hidden bg-card/95 backdrop-blur-lg border-t border-border"
           [attr.aria-label]="'Навігація' | t">
        <div class="flex h-14 items-stretch justify-around">
          @for (item of groups()[0].items; track item.path) {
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
      (keydown.escape)="closeMobile.emit()"
      class="mc-nav-rail w-[220px] shrink-0 border-r border-border bg-linear-to-b from-card to-background flex-col h-dvh">
      <div class="mc-nav-brand flex items-center justify-between gap-2 px-3 py-3">
        <a routerLink="/mc" class="flex items-center gap-2 text-sm font-semibold text-foreground"
           aria-label="Vertep" (click)="closeMobile.emit()">
          <span class="flex size-9 shrink-0 items-center justify-center rounded-lg border border-border bg-background">V</span>
          <span class="mc-nav-label">Vertep</span>
        </a>
        <button type="button" class="hidden md:grid size-7 place-items-center rounded-md text-muted-foreground hover:bg-accent"
                (click)="compact.set(!compact())"
                [attr.aria-label]="(compact() ? 'Розгорнути меню' : 'Згорнути меню') | t"
                [attr.aria-expanded]="!compact()" aria-controls="mc-navigation">
          <span aria-hidden="true">{{ compact() ? '›' : '‹' }}</span>
        </button>
        <button type="button" class="md:hidden text-xs text-muted-foreground hover:text-foreground"
                (click)="closeMobile.emit()" aria-label="Закрити меню">✕</button>
      </div>
      <nav id="mc-navigation" [attr.aria-label]="'Навігація' | t" class="flex-1 overflow-y-auto px-2 space-y-3 pb-3">
        @for (group of groups(); track group.label) {
          <section class="space-y-0.5">
            <h2 class="mc-nav-label">
              <button type="button" (click)="toggleGroup(group.label)"
                      [attr.aria-expanded]="!isCollapsed(group.label)"
                      class="flex w-full items-center justify-between px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground hover:text-foreground">
                {{ group.label | t }}
                <span aria-hidden="true" class="transition-transform" [class.-rotate-90]="isCollapsed(group.label)">⌄</span>
              </button>
            </h2>
            @if (compact() || !isCollapsed(group.label)) {
            @for (item of group.items; track item.path) {
              <a [routerLink]="item.path" routerLinkActive="bg-accent text-accent-foreground"
                 [routerLinkActiveOptions]="{ paths: item.path === '/mc' || item.path === '/mc/modules' ? 'exact' : 'subset', queryParams: 'ignored', fragment: 'ignored', matrixParams: 'ignored' }"
                 ariaCurrentWhenActive="page" [attr.aria-label]="item.label | t" [title]="item.label | t"
                 (click)="closeMobile.emit()"
                 class="mc-nav-link flex items-center gap-2 px-2 py-1.5 rounded-md text-sm text-muted-foreground hover:text-foreground hover:bg-accent/50">
                <svg class="size-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" [attr.d]="icon(item.path)" />
                </svg>
                <span class="mc-nav-label truncate">{{ item.label | t }}</span>
              </a>
            }
            }
          </section>
        }
      </nav>
      <div class="mc-nav-versions p-2 border-t border-border flex items-center gap-2">
        <button type="button" (click)="switchTo('v2')" data-testid="switch-to-v2"
                class="flex-1 px-2.5 py-1.5 rounded-md border border-border text-xs font-semibold text-muted-foreground hover:text-foreground hover:bg-accent/50">
          v2
        </button>
        <button type="button" (click)="switchTo('v3')" data-testid="switch-to-v3"
                class="flex-1 px-2.5 py-1.5 rounded-md border border-border text-xs font-semibold text-muted-foreground hover:text-foreground hover:bg-accent/50">
          v3
        </button>
      </div>
      <button type="button" class="mc-nav-link flex items-center gap-2 mx-2 mb-2 px-2 py-1.5 rounded-md text-sm text-muted-foreground hover:bg-accent"
              [attr.aria-label]="'Вийти' | t" [title]="'Вийти' | t" (click)="logout()">
        <svg class="size-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"
                d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
        </svg>
        <span class="mc-nav-label">{{ 'Вийти' | t }}</span>
      </button>
    </aside>
  `,
})
export class McNavRailComponent {
  private readonly auth = inject(AuthApiService);
  private readonly navigation = inject(NavigationStateService);
  private readonly policy = inject(PolicyService);
  private readonly router = inject(Router);
  private readonly uiVersion = inject(UiVersionService);
  protected readonly isAdmin = computed(() => this.policy.userRole() === 'admin');
  protected readonly compact = signal(false);
  // Collapsed section labels survive reloads, like the original Mission Control rail.
  private readonly collapsedGroups = signal<string[]>(JSON.parse(localStorage.getItem('mc-nav-collapsed') ?? '[]'));

  protected isCollapsed(label: string): boolean {
    return this.collapsedGroups().includes(label);
  }

  protected toggleGroup(label: string): void {
    const next = this.isCollapsed(label)
      ? this.collapsedGroups().filter(item => item !== label)
      : [...this.collapsedGroups(), label];
    this.collapsedGroups.set(next);
    localStorage.setItem('mc-nav-collapsed', JSON.stringify(next));
  }
  mobileOpen = input(false);
  openMobile = output<void>();
  closeMobile = output<void>();

  constructor() {
    this.navigation.refreshModules().subscribe();
    this.navigation.refreshLab();
  }

  protected icon(path: string): string {
    return NAV_ICONS[path.slice(3) || '/'] ?? MODULE_ICON;
  }

  protected logout(): void {
    this.auth.deleteSession().subscribe({
      next: () => this.router.navigate(['/login']),
      error: () => this.router.navigate(['/login']),
    });
  }

  switchTo(version: 'v2' | 'v3'): void {
    this.uiVersion.setVersion(version);
    this.closeMobile.emit();
    this.router.navigate([version === 'v3' ? '/v3' : '/']);
  }

  protected readonly groups = computed(() => {
    const moduleItems = this.navigation.moduleItems()
      .filter(({ path }) => /^\/(characters|brands|published|modules\/[^/]+)$/.test(path))
      .map(item => ({ label: item.label, path: '/mc' + item.path, adminOnly: item.admin_only }));
    const groups: { label: string; items: NavItem[] }[] = [
      { label: 'Робочий простір', items: [
        { label: 'Дашборд', path: '/mc' },
        { label: 'Завдання', path: '/mc/jobs' },
        { label: 'Черга', path: '/mc/queue' },
      ] },
      { label: 'Контент', items: [
        ...moduleItems.filter(item => !item.path.startsWith('/mc/modules/') || item.path === '/mc/modules/storyboard'),
        { label: 'Шаблони', path: '/mc/workflows' },
      ] },
      { label: 'Система', items: [
        { label: 'Вузли', path: '/mc/workers' },
        { label: 'Модулі', path: '/mc/modules' },
        ...moduleItems.filter(item => item.path.startsWith('/mc/modules/') && item.path !== '/mc/modules/storyboard'),
        { label: 'Логи', path: '/mc/logs' },
        { label: 'Стан системи', path: '/mc/health' },
        { label: 'Лабораторія', path: '/mc/lab', adminOnly: true },
        { label: 'Профіль', path: '/mc/profile' },
      ] },
      { label: 'Налаштування', items: [
        { label: 'Налаштування', path: '/mc/settings', adminOnly: true },
      ] },
    ];
    return groups.map(group => ({
      ...group,
      items: group.items.filter(item =>
        (!item.adminOnly || this.isAdmin()) &&
        (item.path !== '/mc/lab' || this.navigation.labConfigured())),
    })).filter(group => group.items.length > 0);
  });
}
