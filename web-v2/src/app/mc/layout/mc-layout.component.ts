import { DOCUMENT } from '@angular/common';
import { Component, computed, effect, inject, signal } from '@angular/core';
import { Router, RouterOutlet } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LanguageSwitchComponent } from '../../shared/language-switch.component';
import { LoadingService } from '../../core/services/loading.service';
import { ConfirmDialogComponent } from '../../shared/confirm-dialog.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { PostSetupDialogComponent } from '../../shared/post-setup-dialog.component';
import { ToastContainerComponent } from '../../shared/toast-container.component';
import { McThemeService } from '../mc-theme.service';
import { MC_SECTIONS, mcSettingsPage } from '../mc-settings-tabs';
import { McNavRailComponent } from '../mc-nav-rail.component';
import { McThemeSelectorComponent } from '../mc-theme-selector.component';

@Component({
  selector: 'app-mc-layout',
  standalone: true,
  imports: [
    RouterOutlet, McNavRailComponent, McThemeSelectorComponent, LanguageSwitchComponent, TPipe,
    ConfirmDialogComponent, LoadingStateComponent, PostSetupDialogComponent, ToastContainerComponent,
  ],
  template: `
    <div class="mc-shell flex h-dvh bg-background text-foreground font-sans"
         [class]="theme.theme()" [class.mc-dark]="theme.isDark()">
      <app-mc-nav-rail [mobileOpen]="mobileMenuOpen()" (openMobile)="mobileMenuOpen.set(true)" (closeMobile)="mobileMenuOpen.set(false)" />
      <div class="flex-1 flex flex-col min-w-0">
        <header class="relative z-20 h-14 shrink-0 bg-card/80 backdrop-blur-xs border-b border-border flex items-center justify-between px-3 md:px-4 gap-2">
          <span class="min-w-0 flex-1 truncate text-sm font-medium">@for (part of pageTitle(); track $index) { {{ $index ? ' / ' : '' }}{{ part | t }}}</span>
          <app-language-switch />
          <app-mc-theme-selector />
        </header>
        <main class="mc-main flex-1 p-4 md:p-6 overflow-y-auto">
          <router-outlet />
        </main>
      </div>
      <app-toast-container />
      <app-confirm-dialog />
      <app-post-setup-dialog />
      @if (loading.loading()) {
        <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/40" data-testid="global-loading-overlay">
          <app-loading-state size="w-16 h-16" />
        </div>
      }
    </div>
  `,
})
export class McLayoutComponent {
  private readonly router = inject(Router);
  protected readonly loading = inject(LoadingService);
  protected readonly pageTitle = computed((): string[] => {
    this.router.lastSuccessfulNavigation();
    let route = this.router.routerState.snapshot.root;
    while (route.firstChild) route = route.firstChild;
    if (route.routeConfig?.path === 'settings') {
      const tab = mcSettingsPage(route.queryParams['tab'], route.fragment);
      const section = MC_SECTIONS.find(item => item.pages.some(page => page.id === tab))!;
      if (section.pages.length > 1) return [section.label, section.pages.find(page => page.id === tab)!.label];
      return [section.label];
    }
    return [route.title ?? ''];
  });
  mobileMenuOpen = signal(false);
  protected readonly theme = inject(McThemeService);
  private readonly document = inject(DOCUMENT);

  constructor() {
    effect(onCleanup => {
      const root = this.document.documentElement;
      root.setAttribute('data-vertep-mc-theme', this.theme.theme());
      if (this.theme.isDark()) root.setAttribute('data-vertep-mc-dark', '');
      onCleanup(() => {
        root.removeAttribute('data-vertep-mc-theme');
        root.removeAttribute('data-vertep-mc-dark');
      });
    });
  }
}
