import { Component, inject, input, output, signal } from '@angular/core';
import { Router, RouterLink, RouterLinkActive } from '@angular/router';
import { AuthApiService } from '../core/api/auth.api';
import { UiVersionService } from '../core/services/ui-version.service';

interface NavItem { label: string; path: string; adminOnly?: boolean; }

@Component({
  selector: 'app-mc-nav-rail',
  standalone: true,
  imports: [RouterLink, RouterLinkActive],
  template: `
    @if (mobileOpen()) {
      <div class="fixed inset-0 z-40 bg-black/50 md:hidden" (click)="closeMobile.emit()"></div>
    }
    <aside
      [class]="mobileOpen() ? 'fixed inset-y-0 left-0 z-50 flex' : 'hidden md:flex'"
      class="w-60 shrink-0 border-r border-border bg-card/95 backdrop-blur flex-col h-screen">
      <div class="px-4 py-4 flex items-center justify-between">
        <span class="text-sm font-semibold text-foreground">Vertep</span>
        <button type="button" class="md:hidden text-xs text-muted-foreground hover:text-foreground"
                (click)="closeMobile.emit()" aria-label="Закрити меню">✕</button>
      </div>
      <nav class="flex-1 overflow-y-auto px-2 space-y-1">
        @for (item of items; track item.path) {
          @if (!item.adminOnly || isAdmin()) {
            <a [routerLink]="item.path" routerLinkActive="bg-accent text-accent-foreground"
               [routerLinkActiveOptions]="{ exact: item.path === '/mc' }"
               (click)="closeMobile.emit()"
               class="block px-3 py-2 rounded-md text-sm text-muted-foreground hover:text-foreground hover:bg-accent/50">
              {{ item.label }}
            </a>
          }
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
  private readonly auth = inject(AuthApiService);
  private readonly router = inject(Router);
  private readonly uiVersion = inject(UiVersionService);
  protected readonly isAdmin = signal(false);
  mobileOpen = input(false);
  closeMobile = output<void>();

  constructor() {
    this.auth.getSession().subscribe({
      next: (session) => this.isAdmin.set(session.role === 'admin'),
      error: () => this.isAdmin.set(false),
    });
  }

  switchTo(version: 'v2' | 'v3'): void {
    this.uiVersion.setVersion(version);
    this.closeMobile.emit();
    this.router.navigate([version === 'v3' ? '/v3' : '/']);
  }

  items: NavItem[] = [
    { label: 'Дашборд', path: '/mc' },
    { label: 'Завдання', path: '/mc/jobs' },
    { label: 'Черга', path: '/mc/queue' },
    { label: 'Опубліковано', path: '/mc/published' },
    { label: 'Персонажі', path: '/mc/characters' },
    { label: 'Бренди', path: '/mc/brands' },
    { label: 'Сторіборд', path: '/mc/storyboard' },
    { label: 'Шаблони', path: '/mc/workflows' },
    { label: 'Вузли', path: '/mc/workers' },
    { label: 'Модулі', path: '/mc/modules' },
    { label: 'Логи', path: '/mc/logs' },
    { label: 'Стан системи', path: '/mc/health' },
    { label: 'Лабораторія', path: '/mc/lab', adminOnly: true },
    { label: 'Налаштування', path: '/mc/settings', adminOnly: true },
    { label: 'Профіль', path: '/mc/profile' },
  ];
}
