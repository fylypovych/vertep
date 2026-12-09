import { LanguageSwitchComponent } from '../shared/language-switch.component';
import { TPipe } from '../core/i18n/t.pipe';
import { ChangeDetectorRef, Component, OnInit, OnDestroy, HostListener, signal } from '@angular/core';
import { Router, NavigationEnd, RouterModule } from '@angular/router';
import { CommonModule } from '@angular/common';
import { filter, Subscription } from 'rxjs';
import { SidebarService } from '../core/services/sidebar.service';
import { ThemeService } from '../core/services/theme.service';
import { UiVersionService } from '../core/services/ui-version.service';
import { AuthApiService } from '../core/api/auth.api';
import { SystemApiService } from '../core/api/system.api';
import { PolicyService, SystemMode } from '../core/services/policy.service';

const PAGE_TITLES: Record<string, { title: string; subtitle: string }> = {
  '':           { title: 'Дашборд',      subtitle: 'Огляд системи Vertep' },
  'jobs':       { title: 'Завдання',      subtitle: 'Управління завданнями' },
  'queue':      { title: 'Черга виконання', subtitle: 'Виконання завдань' },
  'published':  { title: 'Опубліковане',  subtitle: 'Опублікований контент' },
  'workers':    { title: 'Вузли',         subtitle: 'Вузли та їх стан' },
  'characters': { title: 'Персонажі',     subtitle: 'Персонажі контенту' },
  'workflows':  { title: 'Шаблони обробки', subtitle: 'Workflow обробки контенту' },
  'brands':     { title: 'Бренди',        subtitle: 'Бренди та канали' },
  'operations': { title: 'Операції',      subtitle: 'Операції системи' },
  'alerts':     { title: 'Алерти',        subtitle: 'Попередження системи' },
  'logs':       { title: 'Журнали',       subtitle: 'Журнали подій' },
  'health':     { title: 'Стан системи',  subtitle: 'Діагностика системи' },
  'modules':    { title: 'Модулі',        subtitle: 'Модулі та вузли' },
  'settings':   { title: 'Налаштування',  subtitle: 'Системні налаштування' },
  'profile':    { title: 'Профіль',       subtitle: 'Профіль користувача' },
};

@Component({
  selector: 'app-header',
  standalone: true,
  imports: [LanguageSwitchComponent, TPipe, CommonModule, RouterModule],
  templateUrl: './header.component.html',
})
export class HeaderComponent implements OnInit, OnDestroy {
  // #518: signals, so the title follows in-app navigation (plain fields kept the previous page's).
  readonly title = signal('Дашборд');
  readonly subtitle = signal('Огляд системи Vertep');
  systemState = 'Невизначений';
  systemOk = false;
  isDark = false;
  userInitialSig = signal('A');
  showProfileMenu = false;
  systemReason: string | null = null;

  private subs = new Subscription();

  constructor(
    private router: Router,
    private sidebarService: SidebarService,
    private themeService: ThemeService,
    private uiVersion: UiVersionService,
    private auth: AuthApiService,
    private system: SystemApiService,
    private policy: PolicyService,
    private changeDetector: ChangeDetectorRef,
  ) {}

  ngOnInit(): void {
    this.isDark = this.themeService.isDark;
    this.subs.add(this.themeService.dark$.subscribe(d => { this.isDark = d; }));
    this.updateTitle(this.router.url);
    this.subs.add(
      this.router.events.pipe(filter(e => e instanceof NavigationEnd))
        .subscribe(e => this.updateTitle((e as NavigationEnd).urlAfterRedirects))
    );
    this.loadSystemState();
    this.loadUserProfile();
    const id = setInterval(() => { this.loadSystemState(); this.policy.refresh(); }, 30_000);
    this.subs.add(new Subscription(() => clearInterval(id)));
  }

  ngOnDestroy(): void { this.subs.unsubscribe(); }

  @HostListener('document:click', ['$event'])
  onDocumentClick(event: MouseEvent): void {
    const target = event.target as HTMLElement;
    if (!target.closest('.profile-menu-container')) {
      this.showProfileMenu = false;
    }
  }

  toggleSidebar(): void { this.sidebarService.toggle(); }
  toggleTheme(): void   { this.themeService.toggle(); }

  switchToV3(): void {
    this.uiVersion.setVersion('v3');
    const target = this.uiVersion.toV3Route(this.router.url);
    this.router.navigate([target.path], { queryParams: target.queryParams, fragment: target.fragment });
  }

  switchToMc(): void {
    this.uiVersion.setVersion('mc');
    this.router.navigate(['/mc']);
  }

  toggleProfileMenu(): void {
    this.showProfileMenu = !this.showProfileMenu;
  }

  logout(): void {
    this.auth.deleteSession().subscribe({
      next:  () => this.router.navigate(['/login']),
      error: () => this.router.navigate(['/login']),
    });
  }

  private updateTitle(url: string): void {
    const segment = url.replace(/^\//, '').split('?')[0].split('#')[0];
    const firstSegment = segment.split('/')[0];
    const info = PAGE_TITLES[firstSegment] ?? PAGE_TITLES[''];
    this.title.set(info.title);
    this.subtitle.set(info.subtitle);
  }

  private loadSystemState(): void {
    this.system.status().subscribe({
      next: (s) => {
        const state = (s.system?.state?.toUpperCase() ?? 'UNAVAILABLE') as SystemMode;
        const labels: Record<string, string> = {
          NORMAL: 'Нормальний', OK: 'Працює', HEALTHY: 'Працює',
          MAINTENANCE: 'Обслуговування', UPDATING: 'Оновлення',
          EMERGENCY: 'Аварія', FAILED: 'Помилка', ERROR: 'Помилка',
          RECOVERING: 'Відновлення', READ_ONLY: 'Тільки читання',
          UNAVAILABLE: 'Недоступний',
        };
        this.systemState = labels[state] ?? 'Невідомий';
        this.systemOk = ['NORMAL', 'OK', 'HEALTHY'].includes(state);
        this.systemReason = s.system?.reason || null;
        this.changeDetector.markForCheck();
      },
      error: () => { this.systemState = 'Недоступний'; this.systemOk = false; this.changeDetector.markForCheck(); },
    });
  }

  private loadUserProfile(): void {
    this.auth.getUserProfile().subscribe({
      next: (p) => {
        this.userInitialSig.set((p.user?.charAt(0) || 'A').toUpperCase());
        // Єдине джерело правди про роль — PolicyService (signal); header читає з нього.
        // Issue #75 S1: роль приймається лише з валідованої identity.
        this.policy.userRole.set(p.role);
      },
      // Помилка профілю не змінює вже підтверджену guard роль, але й не підвищує її.
      error: () => { this.userInitialSig.set('A'); },
    });
  }

  get roleLabel(): string {
    return this.policy.userRole() === 'admin' ? 'Адмін' : 'Модератор';
  }

  get roleFullLabel(): string {
    return this.policy.userRole() === 'admin' ? 'Адміністратор' : 'Модератор';
  }

  getSystemStateReason(): string | null {
    return this.systemReason;
  }
}
