import { TPipe } from '../../core/i18n/t.pipe';
import { NavigationStateService } from '../../core/services/navigation-state.service';
import { Component, inject, input, OnDestroy, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { NavigationEnd, Router, RouterLink } from '@angular/router';
import { filter, Subscription } from 'rxjs';
import { RemoteState } from '../../core/state/remote-state';
import { SystemInfoSectionComponent } from '../../settings/sections/system-info.section';
import { RequestLimitSectionComponent } from '../../settings/sections/request-limit.section';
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
import { MC_SETTINGS_TABS } from '../mc-settings-tabs';


@Component({
  selector: 'app-mc-settings',
  standalone: true,
    imports: [
    CommonModule, RouterLink, TPipe,
    SystemInfoSectionComponent,
    RequestLimitSectionComponent,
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
            @case ('system') { <app-settings-system-info /> <div class="mt-4"><app-settings-request-limit /></div> }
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

  readonly tabs = MC_SETTINGS_TABS;
}
