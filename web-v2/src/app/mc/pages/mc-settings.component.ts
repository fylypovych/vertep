import { TPipe } from '../../core/i18n/t.pipe';
import { NavigationStateService } from '../../core/services/navigation-state.service';
import { Component, inject, input, OnDestroy, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { NavigationEnd, Router, RouterLink } from '@angular/router';
import { filter, Subscription } from 'rxjs';
import { RemoteState } from '../../core/state/remote-state';
import { PublishingSectionComponent } from '../../settings/sections/publishing.section';
import { RequestLimitSectionComponent } from '../../settings/sections/request-limit.section';
import { ShareSectionComponent } from '../../settings/sections/share.section';
import { BrandingSectionComponent } from '../../settings/sections/branding.section';
import { ProvidersSectionComponent } from '../../settings/sections/providers.section';
import { VideoEngineSectionComponent } from '../../settings/sections/video-engine.section';
import { WorkflowModeSectionComponent } from '../../settings/sections/workflow-mode.section';
import { ModelsSectionComponent } from '../../settings/sections/models.section';
import { ComfyuiCheckpointComponent } from '../../settings/sections/comfyui-checkpoint.component';
import { DispatchSectionComponent } from '../../settings/sections/dispatch.section';
import { LabConnectionComponent } from '../../lab/lab-connection.component';
import { TelegramSectionComponent } from '../../settings/sections/telegram.section';
import { SecretsSectionComponent } from '../../settings/sections/secrets.section';
import { UsersSectionComponent } from '../../settings/sections/users.section';
import { SecuritySectionComponent } from '../../settings/sections/security.section';
import { UpdateSectionComponent } from '../../settings/sections/update.section';
import { BackupSectionComponent } from '../../settings/sections/backup.section';
import { MaintenanceSectionComponent } from '../../settings/sections/maintenance.section';
import { MC_SETTINGS_TABS } from '../mc-settings-tabs';

const LEGACY_TAB_MAP: Record<string, string> = {
  system: 'general',
  publishing: 'general',
  branding: 'general',
  share: 'general',
  providers: 'pipeline',
  'video-engine': 'pipeline',
  'workflow-mode': 'pipeline',
  models: 'models',
  dispatch: 'dispatch',
  lab: 'dispatch',
  telegram: 'integrations',
  secrets: 'integrations',
  users: 'access',
  security: 'access',
  update: 'maintenance',
  backup: 'maintenance',
};

@Component({
  selector: 'app-mc-settings',
  standalone: true,
  imports: [
    CommonModule, RouterLink, TPipe,
    PublishingSectionComponent,
    RequestLimitSectionComponent,
    ShareSectionComponent,
    BrandingSectionComponent,
    ProvidersSectionComponent,
    VideoEngineSectionComponent,
    WorkflowModeSectionComponent,
    ModelsSectionComponent,
    ComfyuiCheckpointComponent,
    DispatchSectionComponent,
    LabConnectionComponent,
    TelegramSectionComponent,
    SecretsSectionComponent,
    UsersSectionComponent,
    SecuritySectionComponent,
    UpdateSectionComponent,
    BackupSectionComponent,
    MaintenanceSectionComponent,
  ],
  template: `
    <div class="space-y-6" data-testid="settings-page">
      @if (showSectionNavigation()) {
        <nav [attr.aria-label]="'Налаштування' | t"
             class="mc-settings-nav flex flex-wrap gap-1 border-b border-border pb-2">
          @for (tab of tabs; track tab.id) {
            <a routerLink="." [queryParams]="{ tab: tab.id }"
               [attr.aria-current]="activeTab() === tab.id ? 'page' : null"
               [class.bg-accent]="activeTab() === tab.id"
               class="rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-foreground">
              {{ tab.label | t }}
            </a>
          }
        </nav>
      }
      <div class="min-w-0">
        @switch (activeTab()) {
          @case ('general') {
            <div class="space-y-6">
              <app-settings-publishing />
              <app-settings-request-limit />
              <app-settings-share />
              <app-settings-branding />
            </div>
          }
          @case ('pipeline') {
            <div class="space-y-6">
              <app-settings-providers />
              <app-settings-video-engine />
              <app-settings-workflow-mode />
            </div>
          }
          @case ('models') {
            <div class="space-y-6">
              <app-settings-models />
              <div class="bg-white rounded-xl border border-slate-200 p-5">
                <h3 class="text-lg font-semibold mb-2">{{ 'Моделі зображень (ComfyUI)' | t }}</h3>
                <app-comfyui-checkpoint />
              </div>
            </div>
          }
          @case ('dispatch') {
            <div class="space-y-6">
              <app-settings-dispatch />
              <div class="bg-white rounded-xl border border-slate-200 p-5">
                <h3 class="text-lg font-semibold mb-2">{{ 'Лабораторія (LAB)' | t }}</h3>
                <app-lab-connection />
              </div>
            </div>
          }
          @case ('integrations') {
            <div class="space-y-6">
              <app-settings-telegram />
              <app-settings-secrets [showTelegramHint]="false" />
            </div>
          }
          @case ('access') {
            <div class="space-y-6">
              <app-settings-users />
              <app-settings-security />
            </div>
          }
          @case ('maintenance') {
            <div class="space-y-6">
              <app-settings-update />
              <app-settings-backup />
              <app-settings-maintenance />
            </div>
          }
        }
      </div>
    </div>
  `,
})
export class McSettingsComponent implements OnInit, OnDestroy {
  readonly showSectionNavigation = input(false);
  protected readonly navigation = inject(NavigationStateService);
  readonly activeTab = signal('general');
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
    if (tab === 'connection-status') {
      this.router.navigate(['/mc/health'], { replaceUrl: true });
      return;
    }
    const mapped = tab ? (LEGACY_TAB_MAP[tab] ?? tab) : 'general';
    this.activeTab.set(this.tabs.some(item => item.id === mapped) ? mapped : 'general');
  }

  readonly tabs = MC_SETTINGS_TABS;
}
