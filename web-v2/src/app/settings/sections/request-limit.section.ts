import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RequestLimitSettings, SettingsApiService } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';
import { PolicyService } from '../../core/services/policy.service';

/** Settings → Загальне: the largest request (bounds the longest video a job can return) and the largest uploaded files. */
@Directive()
export abstract class RequestLimitSectionController implements OnInit {
  limitMb = signal<number | null>(null);
  minMb = signal(1);
  maxMb = signal(256);
  fileMb = signal<number | null>(null);
  maxFileMb = signal(250);
  knowledgeMb = signal<number | null>(null);
  maxKnowledgeMb = signal(50);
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
    this.settingsApi.saveRequestLimitSettings({
      max_request_mb: Number(this.limitMb()), max_file_mb: Number(this.fileMb()), max_knowledge_mb: Number(this.knowledgeMb()),
    }).subscribe({
      next: (value) => {
        this.saving.set(false);
        this.apply(value);
        this.toast.show('Ліміти розміру збережено', 'success');
      },
      error: (err) => {
        this.saving.set(false);
        this.error.set(err.message);
      },
    });
  }

  private apply(value: RequestLimitSettings): void {
    this.limitMb.set(value.max_request_mb);
    if (value.min_mb) this.minMb.set(value.min_mb);
    if (value.max_mb) this.maxMb.set(value.max_mb);
    this.fileMb.set(value.max_file_mb ?? null);
    this.knowledgeMb.set(value.max_knowledge_mb ?? null);
    if (value.max_file_mb_ceiling) this.maxFileMb.set(value.max_file_mb_ceiling);
    if (value.max_knowledge_mb_ceiling) this.maxKnowledgeMb.set(value.max_knowledge_mb_ceiling);
  }
}

@Component({
  selector: 'app-settings-request-limit',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule],
  template: `<div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-request-limit">
    <h3 class="text-lg font-semibold mb-1">{{ 'Ліміти розміру' | t }}</h3>
    <p class="text-sm text-slate-600 mb-4">{{ 'Розмір запиту обмежує готовий ролик, який вузол може повернути: відео передається всередині запиту і стає приблизно на третину більшим. Файли теж мають у нього вміститися.' | t }}</p>
    <div *ngIf="error()" class="text-red-600 text-sm mb-2" data-testid="request-limit-error">{{ error()! | t }}</div>
    <label class="block text-sm font-medium text-slate-700 mb-1" for="request-limit-mb">{{ 'Максимальний розмір запиту, МБ' | t }}</label>
    <input id="request-limit-mb" type="number" data-testid="request-limit-mb" [min]="minMb()" [max]="maxMb()" step="1"
           [ngModel]="limitMb()" (ngModelChange)="limitMb.set($event)" [disabled]="!canEdit()"
           class="w-40 px-3 py-2 border border-slate-200 rounded-lg text-sm">
    <p class="text-xs text-slate-500 mt-1 mb-4">{{ 'Від' | t }} {{ minMb() }} {{ 'до' | t }} {{ maxMb() }} {{ 'МБ' | t }}</p>
    <label class="block text-sm font-medium text-slate-700 mb-1" for="file-limit-mb">{{ 'Найбільший файл у Медіатеці та PDF-книга, МБ' | t }}</label>
    <input id="file-limit-mb" type="number" data-testid="file-limit-mb" [min]="minMb()" [max]="maxFileMb()" step="1"
           [ngModel]="fileMb()" (ngModelChange)="fileMb.set($event)" [disabled]="!canEdit()"
           class="w-40 px-3 py-2 border border-slate-200 rounded-lg text-sm">
    <p class="text-xs text-slate-500 mt-1 mb-4">{{ 'Від' | t }} {{ minMb() }} {{ 'до' | t }} {{ maxFileMb() }} {{ 'МБ' | t }}</p>
    <label class="block text-sm font-medium text-slate-700 mb-1" for="knowledge-limit-mb">{{ 'Найбільша книга знань в інших форматах, МБ' | t }}</label>
    <input id="knowledge-limit-mb" type="number" data-testid="knowledge-limit-mb" [min]="minMb()" [max]="maxKnowledgeMb()" step="1"
           [ngModel]="knowledgeMb()" (ngModelChange)="knowledgeMb.set($event)" [disabled]="!canEdit()"
           class="w-40 px-3 py-2 border border-slate-200 rounded-lg text-sm">
    <p class="text-xs text-slate-500 mt-1 mb-4">{{ 'Від' | t }} {{ minMb() }} {{ 'до' | t }} {{ maxKnowledgeMb() }} {{ 'МБ' | t }}</p>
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
