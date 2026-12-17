import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { SettingsApiService } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';
import { PolicyService } from '../../core/services/policy.service';

/** Settings → Загальне: the largest request CORE accepts, which bounds the longest video a job can return. */
@Directive()
export abstract class RequestLimitSectionController implements OnInit {
  limitMb = signal<number | null>(null);
  minMb = signal(1);
  maxMb = signal(256);
  saving = signal(false);
  error = signal<string | null>(null);
  readonly canEdit = computed(() => this.policy.can('update_settings').allowed);

  constructor(private settingsApi: SettingsApiService, private toast: ToastService, private policy: PolicyService) {}

  ngOnInit(): void {
    this.settingsApi.requestLimitSettings().subscribe({
      next: (value) => this.apply(value),
      error: (err) => this.error.set(err.message),
    });
  }

  save(): void {
    if (this.saving()) return;
    this.saving.set(true);
    this.error.set(null);
    this.settingsApi.saveRequestLimitSettings({ max_request_mb: Number(this.limitMb()) }).subscribe({
      next: (value) => {
        this.saving.set(false);
        this.apply(value);
        this.toast.show('Ліміт розміру запиту збережено', 'success');
      },
      error: (err) => {
        this.saving.set(false);
        this.error.set(err.message);
      },
    });
  }

  private apply(value: { max_request_mb: number; min_mb?: number; max_mb?: number }): void {
    this.limitMb.set(value.max_request_mb);
    if (value.min_mb) this.minMb.set(value.min_mb);
    if (value.max_mb) this.maxMb.set(value.max_mb);
  }
}

@Component({
  selector: 'app-settings-request-limit',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule],
  template: `<div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-request-limit">
    <h3 class="text-lg font-semibold mb-1">{{ 'Максимальний розмір запиту' | t }}</h3>
    <p class="text-sm text-slate-600 mb-4">{{ 'Обмежує розмір готового ролика, який вузол може повернути: відео передається всередині запиту і стає приблизно на третину більшим.' | t }}</p>
    <div *ngIf="error()" class="text-red-600 text-sm mb-2" data-testid="request-limit-error">{{ error()! | t }}</div>
    <label class="block text-sm font-medium text-slate-700 mb-1" for="request-limit-mb">{{ 'Ліміт, МБ' | t }}</label>
    <input id="request-limit-mb" type="number" data-testid="request-limit-mb" [min]="minMb()" [max]="maxMb()" step="1"
           [ngModel]="limitMb()" (ngModelChange)="limitMb.set($event)" [disabled]="!canEdit()"
           class="w-40 px-3 py-2 border border-slate-200 rounded-lg text-sm">
    <p class="text-xs text-slate-500 mt-1 mb-4">{{ 'Від' | t }} {{ minMb() }} {{ 'до' | t }} {{ maxMb() }} {{ 'МБ' | t }}</p>
    <button class="px-3 py-1 bg-emerald-600 text-white rounded text-sm disabled:opacity-50" data-testid="request-limit-save"
            [disabled]="!canEdit() || saving()" (click)="save()">{{ (saving() ? 'Збереження...' : 'Зберегти') | t }}</button>
  </div>`,
})
export class RequestLimitSectionComponent extends RequestLimitSectionController {}

@Component({
  selector: "app-mc-settings-request-limit",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule],
  templateUrl: "../../mc/settings/request-limit.component.html",
})
export class McRequestLimitSectionComponent extends RequestLimitSectionController {}
