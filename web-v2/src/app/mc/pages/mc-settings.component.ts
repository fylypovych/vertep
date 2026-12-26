import { TPipe } from '../../core/i18n/t.pipe';
import { Component, effect, inject, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { FormsModule } from '@angular/forms';
import { SystemInfoSectionComponent } from '../../settings/sections/system-info.section';
import { IntegrationsSectionComponent } from '../../settings/sections/integrations.section';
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
import { MC_SECTIONS, mcSettingsPage } from '../mc-settings-tabs';

/** One sidebar page per screen: `/mc/settings?tab=<id>`, ids are in MC_SECTIONS. */
@Component({
  selector: 'app-mc-settings',
  standalone: true,
  imports: [
    TPipe, RouterLink, FormsModule, IntegrationsSectionComponent, SystemInfoSectionComponent,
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
        @case ('overview') {
          <section class="bg-card border border-border rounded-xl p-4 mb-4 space-y-3">
            <p class="text-sm text-muted-foreground">{{ 'Відкрийте потрібну категорію або знайдіть параметр за назвою.' | t }}</p>
            <label for="settings-category-search" class="block text-sm font-medium">{{ 'Пошук налаштувань' | t }}</label>
            <input id="settings-category-search" type="search" [ngModel]="search()" (ngModelChange)="search.set($event)"
                   class="w-full min-w-0 max-w-xl rounded-lg border border-border bg-background px-3 py-2 text-sm" [placeholder]="'Пошук' | t">
          </section>
          <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3" data-testid="settings-categories">
            @for (section of filteredSections(); track section.label) {
              <section class="min-w-0 bg-card border border-border rounded-xl p-4">
                <h2 class="flex items-center gap-2 font-semibold text-foreground mb-3">
                  <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path [attr.d]="section.iconPath"/></svg>
                  {{ section.label | t }}
                </h2>
                <div class="flex flex-col gap-1">
                  @for (item of section.pages; track item.id) {
                    <a class="flex items-center justify-between rounded-md p-2 text-sm text-foreground hover:bg-secondary" routerLink="/mc/settings" [queryParams]="{tab:item.id}">
                      {{ item.label | t }} <span aria-hidden="true">›</span>
                    </a>
                  }
                </div>
              </section>
            } @empty {
              <p class="text-sm text-muted-foreground">{{ 'Немає даних' | t }}</p>
            }
          </div>
        }
        @case ('system-info') { <app-settings-system-info /> }
        @case ('connection-status') { <app-settings-integrations /> }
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
  readonly search = signal('');
  filteredSections() {
    const term = this.search().trim().toLocaleLowerCase();
    return MC_SECTIONS.map(s => ({
      ...s, pages: s.label.toLocaleLowerCase().includes(term) ? s.pages
        : s.pages.filter(p => p.label.toLocaleLowerCase().includes(term) || p.id.includes(term))
    })).map(s => ({...s, pages:s.pages.filter(p => p.id !== 'overview')})).filter(s => s.pages.length > 0);
  }

  constructor() {
    effect(() => {
      this.router.lastSuccessfulNavigation();
      if (!this.router.url.startsWith('/mc/settings')) return;
      const { queryParams, fragment } = this.router.parseUrl(this.router.url);
      const tab = queryParams['tab'];
      const page = mcSettingsPage(tab, fragment);
      this.activeTab.set(page);
      // Old links land on the new address, so the sidebar marks the right page.
      if (page !== tab) void this.router.navigate(['/mc/settings'], { queryParams: { ...queryParams, tab: page }, fragment: fragment ?? undefined, replaceUrl: true });
    });
  }
}
