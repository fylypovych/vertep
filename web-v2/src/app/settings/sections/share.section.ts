import { Component, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { TPipe } from '../../core/i18n/t.pipe';
import { SettingsApiService, ShareSettings } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';

@Component({
  selector: 'app-settings-share',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule],
  template: `
  <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-share">
    <h3 class="text-lg font-semibold mb-4">{{ 'Спільна мережева тека /vertep_share' | t }}</h3>
    <p class="text-sm text-slate-600 mb-4">{{ 'SMB-доступ до спільної теки Vertep для мережевих пристроїв та вузлів.' | t }}</p>

    <div class="space-y-3">
      <label class="flex items-center gap-2 text-sm text-slate-700">
        <input type="checkbox" [ngModel]="settings().enabled" (ngModelChange)="toggleEnabled($event)">
        {{ 'Увімкнути спільний доступ (SMB)' | t }}
      </label>

      <label class="wizard-label" [class.opacity-50]="!settings().enabled">
        {{ 'Адреса мережевої теки' | t }}
        <input id="shareAddress" type="text" class="wizard-input" [ngModel]="settings().address"
          (ngModelChange)="updateField('address', $event)" placeholder="\\&lt;сервер&gt;\vertep_share"
          [disabled]="!settings().enabled">
      </label>

      <label class="flex items-center gap-2 text-sm text-slate-700" [class.opacity-50]="!settings().enabled">
        <input type="checkbox" [ngModel]="settings().read_only" (ngModelChange)="updateField('read_only', $event)">
        {{ 'Тільки читання для людей (запис лише у inbox/)' | t }}
      </label>

      <p class="text-xs text-slate-500">{{ 'Облікові дані спільного доступу є спільними з обліковими даними Web UI.' | t }}</p>

      @if (settings().configured) {
        <div class="bg-slate-50 rounded-lg p-3 text-sm">
          <p class="font-medium text-slate-900 mb-1">{{ 'Поточний стан:' | t }}</p>
          <p class="text-sm text-slate-600">{{ 'Спільний доступ' | t }}: {{ settings().enabled ? 'увімкнено' : 'вимкнено' }}</p>
          <p class="text-sm text-slate-600">{{ 'Адреса:' | t }} {{ settings().address || '—' }}</p>
          <p class="text-sm text-slate-600">{{ 'Режим:' | t }} {{ settings().read_only ? 'лише читання' : 'читання й запис' }}</p>
        </div>
      }

      <button class="wizard-primary" [disabled]="!settings().address && settings().enabled"
        (click)="save()">{{ 'Зберегти налаштування спільного доступу' | t }}</button>
    </div>
  </div>
  `,
})
export class ShareSectionComponent {
  readonly settings = signal<ShareSettings>({ enabled: false, address: '', read_only: true, configured: false });
  private saving = false;

  constructor(private api: SettingsApiService, private toast: ToastService) {
    void api.shareSettings().then(s => this.settings.set(s));
  }

  toggleEnabled(value: boolean): void {
    this.settings.set({ ...this.settings(), enabled: value });
  }

  updateField(key: 'address' | 'read_only', value: string | boolean): void {
    this.settings.set({ ...this.settings(), [key]: value });
  }

  async save(): Promise<void> {
    if (this.saving) return;
    this.saving = true;
    try {
      const saved = await this.api.saveShareSettings(this.settings()).toPromise();
      this.settings.set(saved);
      this.toast.success('Налаштування спільного доступу збережено');
    } catch {
      this.toast.error('Не вдалося зберегти налаштування спільного доступу');
    } finally {
      this.saving = false;
    }
  }
}
