import { MC_SETTINGS_LAYOUT, SettingsSectionLayout } from './mc-settings-layout';
import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, Input, OnInit, computed, inject, signal } from '@angular/core';
import { TimeoutError, timeout } from 'rxjs';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { SettingsApiService } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';
import { PolicyService } from '../../core/services/policy.service';

/** How long an explicit save may wait for the server before the form is released (#464). */
export const PUBLISHING_SAVE_TIMEOUT_MS = 30_000;

/** Shared controller for the public address used by publishing platforms. */
@Directive()
export abstract class PublishingSectionController implements OnInit {
  @Input() part: 'all' | 'address' = 'all';
  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }
  publicUrl = signal('');
  private dirty = false;
  setDraft(value: string): void {
    this.dirty = true;
    this.publicUrl.set(value);
  }
  saving = signal(false);
  error = signal<string | null>(null);
  readonly canEdit = computed(() => this.policy.can('update_settings').allowed);

  constructor(private settingsApi: SettingsApiService, private toast: ToastService, private policy: PolicyService) {}

  ngOnInit(): void {
    this.settingsApi.publishingSettings().subscribe({
      next: (value) => { if (!this.dirty) this.publicUrl.set(value.public_url); },
      error: (err) => this.error.set(err.message),
    });
  }

  save(): void {
    if (this.saving() || !this.canEdit()) return;
    const submitted = this.publicUrl();
    this.saving.set(true);
    this.error.set(null);
    this.settingsApi.savePublishingSettings({ public_url: submitted })
      // A hung save ends with a local, honest state instead of an endless "saving" (#464).
      // timeout() unsubscribes, which cancels the request: a late answer cannot replace the form.
      .pipe(timeout(PUBLISHING_SAVE_TIMEOUT_MS)).subscribe({
      next: (value) => {
        this.saving.set(false);
        if (this.publicUrl() === submitted) { this.publicUrl.set(value.public_url); this.dirty = false; }
        this.toast.show('Налаштування публікації збережено', 'success');
      },
      error: (err) => {
        this.saving.set(false);
        // The server may or may not have stored the values: say so, keep the draft, allow a retry.
        this.error.set(err instanceof TimeoutError
          ? 'Сервер не відповів вчасно. Невідомо, чи збережено зміни: введені значення лишилися у формі, можна повторити збереження.'
          : err.message);
      },
    });
  }
}

@Component({
  selector: 'app-settings-publishing',
  standalone: true,
  host: { '[attr.data-settings-layout]': 'layout' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule, RouterLink],
  template: `<div class="mc-settings-surface bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-publishing" [attr.data-part]="part">
    <h3 class="text-lg font-semibold mb-1">{{ (part === 'address' ? 'Публічна адреса Vertep' : 'Публікація') | t }}</h3>
    <p *ngIf="part === 'all'" class="text-sm text-slate-600 mb-4" data-testid="publishing-brands-hint">{{ 'Куди публікувати, вирішують бренди: канал і його облікові дані задаються в' | t }}
      <a [routerLink]="[routePrefix + '/brands']" class="text-blue-700">«{{ 'Бренди → Канали' | t }}»</a>.</p>
    <div *ngIf="error()" class="text-red-600 text-sm mb-2" data-testid="publishing-error">{{ error()! | t }}</div>
    <label class="block text-sm font-medium text-slate-700 mb-1" for="publishing-public-url">{{ 'Публічна адреса Vertep' | t }}</label>
    <input id="publishing-public-url" data-testid="publishing-public-url" [ngModel]="publicUrl()" (ngModelChange)="setDraft($event)" [disabled]="!canEdit()"
           placeholder="https://vertep.example.com" class="w-full px-3 py-2 border border-slate-200 rounded-lg text-sm">
    <p class="text-xs text-slate-500 mt-1 mb-4">{{ 'Потрібна для Threads: платформа сама завантажує відео за посиланням, тому адреса має відкриватися з інтернету. Внутрішня адреса не підійде.' | t }}</p>
    <button class="px-3 py-1 bg-emerald-600 text-white rounded text-sm disabled:opacity-50" data-testid="publishing-save"
            [disabled]="!canEdit() || saving()" (click)="save()">{{ (saving() ? 'Збереження...' : 'Зберегти') | t }}</button>
  </div>`,
})
export class PublishingSectionComponent extends PublishingSectionController {
  @Input() layout: SettingsSectionLayout = 'default';
}

@Component({
  selector: 'app-mc-settings-publishing',
  standalone: true,
  host: { 'data-settings-layout': 'mc' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, FormsModule, RouterLink],
  templateUrl: '../../mc/settings/publishing.component.html',
})
export class McPublishingSectionComponent extends PublishingSectionController {}
