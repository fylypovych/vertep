import { Component, computed, inject, signal } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LanguageSwitchComponent } from '../../shared/language-switch.component';
import { McThemeService } from '../mc-theme.service';
import { McNavRailComponent } from '../mc-nav-rail.component';
import { McThemeSelectorComponent } from '../mc-theme-selector.component';

@Component({
  selector: 'app-mc-layout',
  standalone: true,
  imports: [RouterOutlet, McNavRailComponent, McThemeSelectorComponent, LanguageSwitchComponent, TPipe],
  template: `
    <div class="mc-shell flex h-dvh bg-background text-foreground font-sans"
         [class]="theme.theme()" [class.mc-dark]="theme.isDark()">
      <app-mc-nav-rail [mobileOpen]="mobileMenuOpen()" (closeMobile)="mobileMenuOpen.set(false)" />
      <div class="flex-1 flex flex-col min-w-0">
        <header class="h-14 shrink-0 border-b border-border flex items-center justify-between px-4 gap-2">
          <button type="button"
                  class="md:hidden px-2 py-1.5 rounded-md border border-border text-sm text-foreground"
                  (click)="mobileMenuOpen.set(!mobileMenuOpen())"
                  data-testid="mc-mobile-menu-toggle"
                  [attr.aria-expanded]="mobileMenuOpen()" aria-controls="mc-navigation"
                  aria-label="Меню">☰</button>
          <span class="min-w-0 flex-1 truncate text-sm font-medium">{{ pageTitle() | t }}</span>
          <app-language-switch />
          <app-mc-theme-selector />
        </header>
        <main class="flex-1 p-4 md:p-6 overflow-y-auto">
          <router-outlet />
        </main>
      </div>
    </div>
  `,
})
export class McLayoutComponent {
  private readonly router = inject(Router);
  protected readonly pageTitle = computed(() => {
    this.router.lastSuccessfulNavigation();
    let route = this.router.routerState.snapshot.root;
    while (route.firstChild) route = route.firstChild;
    return route.title ?? '';
  });
  mobileMenuOpen = signal(false);
  protected readonly theme = inject(McThemeService);
}
