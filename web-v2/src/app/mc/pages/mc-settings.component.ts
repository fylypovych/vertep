import { TPipe } from '../../core/i18n/t.pipe';
import { Component, effect, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { McPublishingSectionComponent } from '../../settings/sections/publishing.section';
import { McRequestLimitSectionComponent } from '../../settings/sections/request-limit.section';
import { McShareSectionComponent } from '../../settings/sections/share.section';
import { McBrandingSectionComponent } from '../../settings/sections/branding.section';
import { McProvidersSectionComponent } from '../../settings/sections/providers.section';
import { McVideoEngineSectionComponent } from '../../settings/sections/video-engine.section';
import { McWorkflowModeSectionComponent } from '../../settings/sections/workflow-mode.section';
import { McModelsSectionComponent } from '../../settings/sections/models.section';
import { McComfyuiCheckpointComponent } from '../../settings/sections/comfyui-checkpoint.component';
import { McDispatchSectionComponent } from '../../settings/sections/dispatch.section';
import { McLabConnectionComponent } from '../settings/lab-connection.component';
import { McTelegramSectionComponent } from '../../settings/sections/telegram.section';
import { McSecretsSectionComponent } from '../../settings/sections/secrets.section';
import { McUsersSectionComponent } from '../../settings/sections/users.section';
import { McSecuritySectionComponent } from '../../settings/sections/security.section';
import { McUpdateSectionComponent } from '../../settings/sections/update.section';
import { McBackupSectionComponent } from '../../settings/sections/backup.section';
import { McMaintenanceSectionComponent } from '../../settings/sections/maintenance.section';
import { mcSettingsPage } from '../mc-settings-tabs';

/** One sidebar page per screen: `/mc/settings?tab=<id>`, ids are in MC_SECTIONS. */
@Component({
  selector: 'app-mc-settings',
  standalone: true,
  imports: [
    TPipe,
    McPublishingSectionComponent,
    McRequestLimitSectionComponent,
    McShareSectionComponent,
    McBrandingSectionComponent,
    McProvidersSectionComponent,
    McVideoEngineSectionComponent,
    McWorkflowModeSectionComponent,
    McModelsSectionComponent,
    McComfyuiCheckpointComponent,
    McDispatchSectionComponent,
    McLabConnectionComponent,
    McTelegramSectionComponent,
    McSecretsSectionComponent,
    McUsersSectionComponent,
    McSecuritySectionComponent,
    McUpdateSectionComponent,
    McBackupSectionComponent,
    McMaintenanceSectionComponent,
  ],
  template: `
    <div class="mc-settings-page min-w-0 mx-auto w-full max-w-[74rem]" data-testid="settings-page">
      @switch (activeTab()) {
        @case ('update') { <app-mc-settings-update part="system" /> }
        @case ('rolling-update') { <app-mc-settings-update part="rolling" /> }
        @case ('backup') { <app-mc-settings-backup /> }
        @case ('self-test') { <app-mc-settings-maintenance part="self-test" /> }
        @case ('cleanup') { <app-mc-settings-maintenance part="cleanup" /> }
        @case ('restart') { <app-mc-settings-maintenance part="restart" /> }
        @case ('module-archives') { <app-mc-settings-maintenance part="archives" /> }
        @case ('publishing') { <app-mc-settings-publishing /> }
        @case ('request-limit') { <app-mc-settings-request-limit /> }
        @case ('share') { <app-mc-settings-share /> }
        @case ('branding') { <app-mc-settings-branding /> }
        @case ('providers') { <app-mc-settings-providers /> }
        @case ('video-engine') { <app-mc-settings-video-engine /> }
        @case ('workflow-mode') { <app-mc-settings-workflow-mode /> }
        @case ('models') { <app-mc-settings-models part="ollama" /> }
        @case ('comfyui') { <app-mc-comfyui-checkpoint /> }
        @case ('voice') { <app-mc-settings-models part="voice" /> }
        @case ('dispatch') { <app-mc-settings-dispatch part="policy" /> }
        @case ('bindings') { <app-mc-settings-dispatch part="bindings" /> }
        @case ('lab') { <app-mc-lab-connection /> }
        @case ('telegram') { <app-mc-settings-telegram /> }
        @case ('secrets') { <app-mc-settings-secrets [showPublishingHint]="false" /> }
        @case ('users') { <app-mc-settings-users /> }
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
