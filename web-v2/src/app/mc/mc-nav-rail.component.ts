import { Component, computed, inject, input, output } from '@angular/core';
import { Router, RouterLink, RouterLinkActive } from '@angular/router';
import { NavigationStateService } from '../core/services/navigation-state.service';
import { TPipe } from '../core/i18n/t.pipe';
import { PolicyService } from '../core/services/policy.service';
import { UiVersionService } from '../core/services/ui-version.service';

interface NavItem { label: string; path: string; adminOnly?: boolean; }

@Component({
  selector: 'app-mc-nav-rail',
  standalone: true,
  imports: [RouterLink, RouterLinkActive, TPipe],
  template: `
    @if (mobileOpen()) {
      <div class="fixed inset-0 z-40 bg-black/50 md:hidden" (click)="closeMobile.emit()"></div>
    }
    <aside
      [class]="mobileOpen() ? 'fixed inset-y-0 left-0 z-50 flex' : 'hidden md:flex'"
      class="w-[220px] shrink-0 border-r border-border bg-linear-to-b from-card to-background flex-col h-dvh">
      <div class="px-4 py-4 flex items-center justify-between">
        <span class="text-sm font-semibold text-foreground">Vertep</span>
        <button type="button" class="md:hidden text-xs text-muted-foreground hover:text-foreground"
                (click)="closeMobile.emit()" aria-label="Закрити меню">✕</button>
      </div>
      <nav id="mc-navigation" class="flex-1 overflow-y-auto px-2 space-y-3 pb-3">
        @for (group of groups(); track group.label) {
          <section class="space-y-0.5">
            <h2 class="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted-foreground">{{ group.label | t }}</h2>
            @for (item of group.items; track item.path) {
              <a [routerLink]="item.path" routerLinkActive="bg-accent text-accent-foreground"
                 [routerLinkActiveOptions]="{ exact: item.path === '/mc' }" ariaCurrentWhenActive="page"
                 (click)="closeMobile.emit()"
                 class="block px-2 py-1.5 rounded-md text-sm text-muted-foreground hover:text-foreground hover:bg-accent/50">
                {{ item.label | t }}
              </a>
            }
          </section>
        }
      </nav>
      <div class="p-2 border-t border-border flex items-center gap-2">
        <button type="button" (click)="switchTo('v2')" data-testid="switch-to-v2"
                class="flex-1 px-2.5 py-1.5 rounded-md border border-border text-xs font-semibold text-muted-foreground hover:text-foreground hover:bg-accent/50">
          v2
        </button>
        <button type="button" (click)="switchTo('v3')" data-testid="switch-to-v3"
                class="flex-1 px-2.5 py-1.5 rounded-md border border-border text-xs font-semibold text-muted-foreground hover:text-foreground hover:bg-accent/50">
          v3
        </button>
      </div>
    </aside>
  `,
})
export class McNavRailComponent {
  private readonly navigation = inject(NavigationStateService);
  private readonly policy = inject(PolicyService);
  private readonly router = inject(Router);
  private readonly uiVersion = inject(UiVersionService);
  protected readonly isAdmin = computed(() => this.policy.userRole() === 'admin');
  mobileOpen = input(false);
  closeMobile = output<void>();

  constructor() {
    this.navigation.refreshModules().subscribe();
    this.navigation.refreshLab();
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
        { label: 'Налаштування', path: '/mc/settings', adminOnly: true },
        { label: 'Профіль', path: '/mc/profile' },
      ] },
    ];
    return groups.map(group => ({
      ...group,
      items: group.items.filter(item =>
        (!item.adminOnly || this.isAdmin()) &&
        (item.path !== '/mc/lab' || this.navigation.labConfigured())),
    }));
  });
}
