import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { Component, Directive, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { CommonModule } from '@angular/common';
import { TPipe } from '../../core/i18n/t.pipe';
import { SettingsApiService, ShareSettings } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';

// #573 (owner 04.12.2026): SMB only, Web UI login and password, read-only except inbox/.
@Directive()
export abstract class ShareSectionController {
  readonly settings = signal<ShareSettings>({ enabled: false, share: 'vertep_share', users: [] });
  readonly saving = signal(false);
  readonly error = signal<string | null>(null);
  readonly address = `\\\\${window.location.hostname}\\vertep_share`;

  constructor(private api: SettingsApiService, private toast: ToastService) {
    // Without an error handler a failed load (e.g. 401) escapes as an uncaught exception.
    api.shareSettings().subscribe({
      next: (s) => this.settings.set(s),
      error: (err) => this.error.set(err?.message || 'Не вдалося завантажити налаштування спільного доступу'),
    });
  }

  async setEnabled(enabled: boolean): Promise<void> {
    if (this.saving()) return;
    this.saving.set(true);
    try {
      this.settings.set(await firstValueFrom(this.api.saveShareSettings({ enabled })));
      this.toast.show(enabled ? 'Спільний доступ увімкнено' : 'Спільний доступ вимкнено', 'success');
    } catch {
      this.toast.show('Не вдалося змінити спільний доступ', 'error');
    } finally {
      this.saving.set(false);
    }
  }
}

@Component({
  selector: 'app-settings-share',
  standalone: true,
  imports: [TPipe, CommonModule],
  template: `
  <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-share">
    <h3 class="text-lg font-semibold mb-4">{{ 'Спільна мережева тека /vertep_share' | t }}</h3>
    <p class="text-sm text-slate-600 mb-4">{{ 'Доступ по мережі (SMB) до моделей, готових відео й матеріалів Vertep.' | t }}</p>

    @if (error()) { <p class="text-sm text-red-600 mb-3" data-testid="share-error">{{ error() }}</p> }
    <div class="space-y-3">
      <label class="flex items-center gap-2 text-sm text-slate-700">
        <input type="checkbox" data-testid="share-enabled" [checked]="settings().enabled" [disabled]="saving()"
          (change)="setEnabled($any($event.target).checked)">
        {{ 'Увімкнути спільний доступ (SMB)' | t }}
      </label>

      <div class="bg-slate-50 rounded-lg p-3 text-sm space-y-1">
        <p class="text-slate-700">{{ 'Адреса:' | t }} <code data-testid="share-address">{{ address }}</code></p>
        <p class="text-slate-600">{{ 'Логін і пароль — ті самі, що у Web UI. Модератор бачить лише теки своїх брендів.' | t }}</p>
        <p class="text-slate-600">{{ 'Усе доступне лише для читання; адміністратори можуть класти файли в теку inbox.' | t }}</p>
        <p class="text-slate-600">{{ 'Доступ лише з локальних мереж; анонімний вхід вимкнено.' | t }}</p>
      </div>

      <div class="text-sm">
        <p class="font-medium text-slate-900 mb-1">{{ 'Облікові записи з доступом' | t }}</p>
        @if (settings().users?.length) {
          <p class="text-slate-600" data-testid="share-users">{{ settings().users.join(', ') }}</p>
        } @else {
          <p class="text-slate-500">{{ 'Поки немає. Доступ з’являється після входу користувача у Web UI або зміни пароля.' | t }}</p>
        }
      </div>
    </div>
  </div>
  `,
})
export class ShareSectionComponent extends ShareSectionController {}

@Component({
  selector: "app-mc-settings-share",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule],
  templateUrl: "../../mc/settings/share.component.html",
})
export class McShareSectionComponent extends ShareSectionController {}
