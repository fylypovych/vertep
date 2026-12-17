import { TPipe } from '../../core/i18n/t.pipe';
import { Component, effect, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { PublishingSectionComponent } from '../../settings/sections/publishing.section';
import { McRequestLimitSectionComponent } from '../../settings/sections/request-limit.section';
import { McShareSectionComponent } from '../../settings/sections/share.section';
import { McBrandingSectionComponent } from '../../settings/sections/branding.section';
import { ProvidersSectionComponent } from '../../settings/sections/providers.section';
import { McVideoEngineSectionComponent } from '../../settings/sections/video-engine.section';
import { McWorkflowModeSectionComponent } from '../../settings/sections/workflow-mode.section';
import { ModelsSectionComponent } from '../../settings/sections/models.section';
import { ComfyuiCheckpointComponent } from '../../settings/sections/comfyui-checkpoint.component';
import { DispatchSectionComponent } from '../../settings/sections/dispatch.section';
import { LabConnectionComponent } from '../../lab/lab-connection.component';
import { McTelegramSectionComponent } from '../../settings/sections/telegram.section';
import { McSecretsSectionComponent } from '../../settings/sections/secrets.section';
import { UsersSectionComponent } from '../../settings/sections/users.section';
import { McSecuritySectionComponent } from '../../settings/sections/security.section';
import { McUpdateSectionComponent } from '../../settings/sections/update.section';
import { BackupSectionComponent } from '../../settings/sections/backup.section';
import { McMaintenanceSectionComponent } from '../../settings/sections/maintenance.section';
import { mcSettingsPage } from '../mc-settings-tabs';

/** One sidebar page per screen: `/mc/settings?tab=<id>`, ids are in MC_SECTIONS. */
@Component({
  selector: 'app-mc-settings',
  standalone: true,
  imports: [
    TPipe,
    PublishingSectionComponent,
    McRequestLimitSectionComponent,
    McShareSectionComponent,
    McBrandingSectionComponent,
    ProvidersSectionComponent,
    McVideoEngineSectionComponent,
    McWorkflowModeSectionComponent,
    ModelsSectionComponent,
    ComfyuiCheckpointComponent,
    DispatchSectionComponent,
    LabConnectionComponent,
    McTelegramSectionComponent,
    McSecretsSectionComponent,
    UsersSectionComponent,
    McSecuritySectionComponent,
    McUpdateSectionComponent,
    BackupSectionComponent,
    McMaintenanceSectionComponent,
  ],
  template: `
    <div class="mc-settings-page min-w-0 mx-auto w-full max-w-[74rem]" data-testid="settings-page">
      @switch (activeTab()) {
        @case ('update') { <app-mc-settings-update part="system" /> }
        @case ('rolling-update') { <app-mc-settings-update part="rolling" /> }
        @case ('backup') { <app-settings-backup layout="mc" /> }
        @case ('self-test') { <app-mc-settings-maintenance part="self-test" /> }
        @case ('cleanup') { <app-mc-settings-maintenance part="cleanup" /> }
        @case ('restart') { <app-mc-settings-maintenance part="restart" /> }
        @case ('module-archives') { <app-mc-settings-maintenance part="archives" /> }
        @case ('publishing') { <app-settings-publishing layout="mc" /> }
        @case ('request-limit') { <app-mc-settings-request-limit /> }
        @case ('share') { <app-mc-settings-share /> }
        @case ('branding') { <app-mc-settings-branding /> }
        @case ('providers') { <app-settings-providers layout="mc" /> }
        @case ('video-engine') { <app-mc-settings-video-engine /> }
        @case ('workflow-mode') { <app-mc-settings-workflow-mode /> }
        @case ('models') { <app-settings-models layout="mc" part="ollama" /> }
        @case ('comfyui') {
          <div class="bg-card rounded-xl border border-border p-3 md:p-4">
            <h3 class="text-sm font-semibold text-foreground mb-2">{{ 'Моделі зображень (ComfyUI)' | t }}</h3>
            <app-comfyui-checkpoint />
          </div>
        }
        @case ('voice') { <app-settings-models layout="mc" part="voice" /> }
        @case ('dispatch') { <app-settings-dispatch layout="mc" part="policy" /> }
        @case ('bindings') { <app-settings-dispatch layout="mc" part="bindings" /> }
        @case ('lab') {
          <div class="bg-card rounded-xl border border-border p-3 md:p-4">
            <h3 class="text-sm font-semibold text-foreground mb-2">{{ 'Лабораторія (LAB)' | t }}</h3>
            <app-lab-connection />
          </div>
        }
        @case ('telegram') { <app-mc-settings-telegram /> }
        @case ('secrets') { <app-mc-settings-secrets [showPublishingHint]="false" /> }
        @case ('users') { <app-settings-users layout="mc" /> }
        @case ('security') { <app-mc-settings-security part="check" [showPublisherIntegrations]="false" /> }
        @case ('certificates') { <app-mc-settings-security part="certificates" /> }
      }
    </div>
  `,
})
export class McSettingsComponent {
  private readonly router = inject(Router);
  readonly activeTab = signal('');

  constructor() {
    effect(() => {
      this.router.lastSuccessfulNavigation();
      if (!this.router.url.startsWith('/mc/settings')) return;
      const { queryParams, fragment } = this.router.parseUrl(this.router.url);
      const tab = queryParams['tab'];
      if (tab === 'connection-status') {
        void this.router.navigate(['/mc/health'], { replaceUrl: true });
        return;
      }
      const page = mcSettingsPage(tab, fragment);
      this.activeTab.set(page);
      // Old links land on the new address, so the sidebar marks the right page.
      if (page !== tab) void this.router.navigate(['/mc/settings'], { queryParams: { tab: page }, replaceUrl: true });
    });
  }
}
