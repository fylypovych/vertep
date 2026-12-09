import { Component, inject, signal } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { McThemeService } from '../mc-theme.service';
import { McNavRailComponent } from '../mc-nav-rail.component';
import { McThemeSelectorComponent } from '../mc-theme-selector.component';

@Component({
  selector: 'app-mc-layout',
  standalone: true,
  imports: [RouterOutlet, McNavRailComponent, McThemeSelectorComponent],
  template: `
    <div class="mc-shell flex min-h-screen bg-background text-foreground font-sans">
      <app-mc-nav-rail [mobileOpen]="mobileMenuOpen()" (closeMobile)="mobileMenuOpen.set(false)" />
      <div class="flex-1 flex flex-col min-w-0">
        <header class="h-14 border-b border-border flex items-center justify-between md:justify-end px-4 gap-2">
          <button type="button"
                  class="md:hidden px-2 py-1.5 rounded-md border border-border text-sm text-foreground"
                  (click)="mobileMenuOpen.set(!mobileMenuOpen())"
                  data-testid="mc-mobile-menu-toggle"
                  aria-label="Меню">☰</button>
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
  mobileMenuOpen = signal(false);
  constructor() { inject(McThemeService); }
}
