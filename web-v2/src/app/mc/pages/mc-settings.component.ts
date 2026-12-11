import { TPipe } from '../../core/i18n/t.pipe';
import { NavigationStateService } from '../../core/services/navigation-state.service';
import { Component, inject, input, OnDestroy, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { NavigationEnd, Router, RouterLink } from '@angular/router';
import { filter, Subscription } from 'rxjs';
import { RemoteState } from '../../core/state/remote-state';
import { SystemInfoSectionComponent } from '../../settings/sections/system-info.section';
import { TelegramSectionComponent } from '../../settings/sections/telegram.section';
import { SecretsSectionComponent } from '../../settings/sections/secrets.section';
import { ModelsSectionComponent } from '../../settings/sections/models.section';
import { UpdateSectionComponent } from '../../settings/sections/update.section';
import { PublishingSectionComponent } from '../../settings/sections/publishing.section';
import { BackupSectionComponent } from '../../settings/sections/backup.section';
import { SecuritySectionComponent } from '../../settings/sections/security.section';
import { BrandingSectionComponent } from '../../settings/sections/branding.section';
import { IntegrationsSectionComponent } from '../../settings/sections/integrations.section';
import { WorkflowModeSectionComponent } from '../../settings/sections/workflow-mode.section';
import { UsersSectionComponent } from '../../settings/sections/users.section';
import { VideoEngineSectionComponent } from '../../settings/sections/video-engine.section';
import { ShareSectionComponent } from '../../settings/sections/share.section';

@Component({
  selector: 'app-mc-settings',
  standalone: true,
    imports: [
    CommonModule, RouterLink, TPipe,
    SystemInfoSectionComponent,
    TelegramSectionComponent,
    SecretsSectionComponent,
    ModelsSectionComponent,
    UpdateSectionComponent, PublishingSectionComponent,
    BackupSectionComponent,
    SecuritySectionComponent,
    BrandingSectionComponent,
    IntegrationsSectionComponent,
    VideoEngineSectionComponent,
    WorkflowModeSectionComponent,
    UsersSectionComponent,
    ShareSectionComponent,
  ],
  template: `
    <div class="space-y-6" data-testid="settings-page">
        @if (showSectionNavigation()) {
          <nav [attr.aria-label]="'Налаштування' | t"
               class="mc-settings-nav flex flex-wrap gap-1 border-b border-border pb-2">
            @for (tab of tabs; track tab.id) {
              @if (tab.id !== 'backup' || navigation.backupAvailable()) {
                <a routerLink="." [queryParams]="{ tab: tab.id }"
                   [attr.aria-current]="activeTab() === tab.id ? 'page' : null"
                   [class.bg-accent]="activeTab() === tab.id"
                   class="rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-foreground">
                  {{ tab.label | t }}
                </a>
              }
            }
          </nav>
        }
        <div class="min-w-0">
          @switch (activeTab()) {
            @case ('system') { <app-settings-system-info /> }
            @case ('telegram') { <app-settings-telegram /> }
            @case ('publishing') { <app-settings-publishing /> }
            @case ('secrets') { <app-settings-secrets /> }
            @case ('models') { <app-settings-models /> }
            @case ('update') { <app-settings-update /> }
            @case ('backup') { <app-settings-backup /> }
            @case ('security') { <app-settings-security /> }
            @case ('users') { <app-settings-users /> }
            @case ('branding') { <app-settings-branding /> }
            @case ('integrations') { <app-settings-integrations /> }
            @case ('video-engine') { <app-settings-video-engine /> }
            @case ('workflow-mode') { <app-settings-workflow-mode /> }
            @case ('share') { <app-settings-share /> }
          }
        </div>
    </div>
  `,
})
export class McSettingsComponent implements OnInit, OnDestroy {
  readonly showSectionNavigation = input(false);
  protected readonly navigation = inject(NavigationStateService);
  readonly activeTab = signal('system');
  settingsState = new RemoteState<any>({});
  private routeSubscription?: Subscription;

  constructor(private router: Router) {}

  ngOnInit(): void {
    if (this.showSectionNavigation()) this.navigation.refreshBackup();
    this.selectTab(this.router.parseUrl(this.router.url).queryParams['tab']);
    this.routeSubscription = this.router.events
      .pipe(filter(event => event instanceof NavigationEnd))
      .subscribe(() => this.selectTab(this.router.parseUrl(this.router.url).queryParams['tab']));
  }

  ngOnDestroy(): void { this.routeSubscription?.unsubscribe(); }

  private selectTab(tab: string | null): void {
    this.activeTab.set(tab && this.tabs.some(item => item.id === tab) ? tab : 'system');
  }

  readonly tabs = [
    { id: 'integrations', label: 'Стан підключень', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1"/></svg>' },
    { id: 'update', label: 'Оновлення', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/></svg>' },
    { id: 'backup', label: 'Бекапи', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4"/></svg>' },
    { id: 'system', label: 'Загальне', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 12h14M5 12a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v4a2 2 0 01-2 2M5 12a2 2 0 00-2 2v4a2 2 0 002 2h14a2 2 0 002-2v-4a2 2 0 00-2-2"/></svg>' },
    { id: 'publishing', label: 'Публікація', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z"/></svg>' },
    { id: 'telegram', label: 'Telegram-бот', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z"/></svg>' },
    { id: 'models', label: 'Моделі', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z"/></svg>' },
    { id: 'video-engine', label: 'Движок відео', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z"/></svg>' },
    { id: 'workflow-mode', label: 'Режим workflow', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z"/></svg>' },
    { id: 'branding', label: 'Брендинг', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z"/></svg>' },
    { id: 'secrets', label: 'Ключі інтеграцій', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"/></svg>' },
    { id: 'security', label: 'Безпека', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z"/></svg>' },
    { id: 'users', label: 'Користувачі', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 20h5v-2a4 4 0 00-5-3.87M9 20H4v-2a4 4 0 015-3.87m8-4.13a4 4 0 11-8 0 4 4 0 018 0z"/></svg>' },
    { id: 'share', label: 'Спільний доступ', icon: '<svg fill="none" stroke="currentColor" viewBox="0 0 24 24" class="w-4 h-4"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4"/></svg>' },
  ];
}
