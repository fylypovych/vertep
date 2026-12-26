import { Component, HostListener, computed, inject, signal } from '@angular/core';
import { Router, RouterLink, RouterOutlet } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LanguageSwitchComponent } from '../../shared/language-switch.component';
import { AuthApiService } from '../../core/api/auth.api';
import { PolicyService, SystemMode } from '../../core/services/policy.service';
import { LoadingService } from '../../core/services/loading.service';
import { ConfirmDialogComponent } from '../../shared/confirm-dialog.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { PostSetupDialogComponent } from '../../shared/post-setup-dialog.component';
import { ToastContainerComponent } from '../../shared/toast-container.component';
import { McThemeService, bindMcRootTheme } from '../mc-theme.service';
import { MC_SECTIONS, mcSettingsPage } from '../mc-settings-tabs';
import { McNavRailComponent } from '../mc-nav-rail.component';
import { McThemeSelectorComponent } from '../mc-theme-selector.component';

@Component({
  selector: 'app-mc-layout',
  standalone: true,
  imports: [
    RouterOutlet, RouterLink, McNavRailComponent, McThemeSelectorComponent, LanguageSwitchComponent, TPipe,
    ConfirmDialogComponent, LoadingStateComponent, PostSetupDialogComponent, ToastContainerComponent,
  ],
  template: `
    <div class="mc-shell flex h-dvh bg-background text-foreground font-sans"
         [class]="theme.theme()" [class.mc-dark]="theme.isDark()" [class.layout-glass]="theme.layout() === 'glass'">
      <app-mc-nav-rail [mobileOpen]="mobileMenuOpen()" [profileMenuOpen]="profileMenuOpen()"
                       (openMobile)="openMobileMenu()" (closeMobile)="closeMobileMenu()" (logoutRequest)="logout()" />
      <div class="mc-frame flex-1 flex flex-col min-w-0" [attr.inert]="mobileMenuOpen() ? '' : null">
        <header class="mc-topbar mc-header relative z-20 min-h-14 shrink-0 bg-card/80 backdrop-blur-xs border-b border-border flex flex-wrap md:flex-nowrap items-center justify-between px-3 py-1.5 md:px-5 gap-2">
          <nav class="mc-breadcrumb min-w-0 flex-1 truncate text-xs sm:text-sm font-medium text-muted-foreground" [attr.aria-label]="'Шлях' | t">
            <span class="hidden sm:inline" aria-hidden="true">Vertep / </span>
            @for (part of pageTitle(); track $index; let last = $last) {
              @if ($index) { <span aria-hidden="true"> / </span> }
              <span [class.text-foreground]="last" [attr.data-testid]="last ? 'header-title' : null" [attr.aria-current]="last ? 'page' : null">{{ part | t }}</span>
            }
          </nav>
          <div role="status" data-testid="header-system-state"
               class="order-3 md:order-none flex basis-full md:basis-auto md:max-w-[30%] min-w-0 items-center gap-1.5 text-xs"
               [attr.aria-label]="'Стан системи' | t">
            <span class="inline-flex items-center gap-1.5 rounded-full border border-border px-2 py-1 font-semibold shrink-0"
                  [class.text-success]="policy.isNormal()"
                  [class.text-destructive]="policy.isEmergency() || policy.isUnavailable()"
                  [class.text-info]="policy.isReadOnly()"
                  [class.text-warning]="!policy.isNormal() && !policy.isEmergency() && !policy.isUnavailable() && !policy.isReadOnly()">
              <span class="size-1.5 rounded-full bg-current" aria-hidden="true"></span>
              {{ systemStateLabel() | t }}
            </span>
            @if (!policy.isNormal() && policy.systemReason()) {
              <span class="truncate min-w-0 text-muted-foreground" [title]="policy.systemReason()! | t">
                {{ policy.systemReason()! | t }}
              </span>
            }
          </div>
          <div class="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <app-language-switch />
            <app-mc-theme-selector />
            <div class="relative profile-menu-container">
              <button id="mc-profile-menu-toggle" type="button" class="flex items-center gap-1.5 rounded-lg px-1.5 py-1 text-sm hover:bg-accent"
                      (click)="toggleProfileMenu()" [attr.aria-label]="'Меню користувача' | t"
                      [attr.aria-expanded]="profileMenuOpen()" aria-controls="mc-profile-menu">
                <span class="grid size-8 shrink-0 place-items-center rounded-full bg-primary/10 text-primary font-semibold">
                  {{ userInitial() }}
                </span>
                <span class="hidden lg:block">{{ (policy.userRole() === 'admin' ? 'Адмін' : 'Модератор') | t }}</span>
              </button>
              @if (profileMenuOpen()) {
                <div id="mc-profile-menu" class="absolute right-0 top-full mt-1 w-52 max-w-[85vw] rounded-lg border border-border bg-popover text-popover-foreground shadow-lg z-50 p-1"
                     role="group" [attr.aria-label]="'Меню користувача' | t">
                  <div class="px-3 py-2 border-b border-border mb-1">
                    @if (policy.userName()) { <p class="truncate text-sm font-semibold">{{ policy.userName() }}</p> }
                    <p class="text-xs text-muted-foreground">{{ (policy.userRole() === 'admin' ? 'Адміністратор' : 'Модератор') | t }}</p>
                  </div>
                  <a id="mc-profile-menu-first" routerLink="/mc/profile" (click)="closeProfileMenu(false)"
                     class="block rounded-md px-3 py-2 text-sm hover:bg-accent">{{ 'Профіль' | t }}</a>
                  <a routerLink="/mc/profile" fragment="password" (click)="closeProfileMenu(false)"
                     class="block rounded-md px-3 py-2 text-sm hover:bg-accent">{{ 'Змінити пароль' | t }}</a>
                  <button type="button" (click)="logout()" class="w-full text-left rounded-md px-3 py-2 text-sm text-destructive hover:bg-accent">
                    {{ 'Вийти' | t }}
                  </button>
                </div>
              }
            </div>
          </div>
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
  private readonly auth = inject(AuthApiService);
  protected readonly policy = inject(PolicyService);
  protected readonly profileMenuOpen = signal(false);
  protected readonly userInitial = computed(() => this.policy.userName()?.trim().charAt(0).toUpperCase() || '•');
  protected readonly systemStateLabel = computed(() => {
    const labels: Record<SystemMode, string> = {
      NORMAL: 'Нормальний', MAINTENANCE: 'Обслуговування', UPDATING: 'Оновлення',
      RECOVERING: 'Відновлення', READ_ONLY: 'Тільки читання', EMERGENCY: 'Аварія',
      UNAVAILABLE: 'Недоступний',
    };
    return this.policy.stateLoaded() ? labels[this.policy.systemState()] : 'Невизначений';
  });
  protected toggleProfileMenu(): void {
    if (this.profileMenuOpen()) this.closeProfileMenu();
    else {
      this.profileMenuOpen.set(true);
      requestAnimationFrame(() => document.getElementById('mc-profile-menu-first')?.focus());
    }
  }
  protected closeProfileMenu(restoreFocus = true): void {
    if (!this.profileMenuOpen()) return;
    this.profileMenuOpen.set(false);
    if (restoreFocus) requestAnimationFrame(() => document.getElementById('mc-profile-menu-toggle')?.focus());
  }
  @HostListener('document:click', ['$event'])
  protected onOutsideProfileClick(event: MouseEvent): void {
    if (this.profileMenuOpen() && !(event.target as Element | null)?.closest?.('.profile-menu-container')) this.closeProfileMenu(false);
  }
  @HostListener('document:keydown.escape')
  protected onProfileEscape(): void { this.closeProfileMenu(); }
  protected logout(): void {
    this.closeProfileMenu(false);
    this.closeMobileMenu(false);
    this.auth.deleteSession().subscribe({
      next: () => this.router.navigate(['/login']),
      error: () => this.router.navigate(['/login']),
    });
  }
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
    if (route.routeConfig?.path === 'files') {
      const view = route.queryParams['view'];
      if (view === 'knowledge') return ['Знання'];
      return ['Медіатека', view === 'gallery' ? 'Галерея' : view === 'library' ? 'Бібліотека' : 'Файловий менеджер'];
    }
    return [route.title ?? ''];
  });
  readonly mobileMenuOpen = signal(false);
  protected openMobileMenu(): void {
    this.closeProfileMenu(false);
    this.mobileMenuOpen.set(true);
    requestAnimationFrame(() => document.getElementById('mc-nav-close')?.focus());
  }
  protected closeMobileMenu(restoreFocus = true): void {
    if (!this.mobileMenuOpen()) return;
    this.mobileMenuOpen.set(false);
    if (restoreFocus) requestAnimationFrame(() =>
      document.querySelector<HTMLElement>('[data-testid="mc-mobile-menu-toggle"]')?.focus());
  }
  @HostListener('window:resize')
  protected onViewportResize(): void {
    if (window.innerWidth >= 768) this.closeMobileMenu(false);
  }

  protected readonly theme = inject(McThemeService);
  constructor() {
    bindMcRootTheme();
  }
}
