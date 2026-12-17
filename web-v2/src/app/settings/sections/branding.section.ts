import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

@Directive()
export abstract class BrandingSectionController implements OnInit {
  logoUrl = signal<string | null>(null);
  uploading = signal(false);
  logoError = signal<string | null>(null);

  constructor(private resources: ResourcesApiService, private toast: ToastService, private confirm: ConfirmService) {}

  ngOnInit(): void { this.loadLogo(); }

  loadLogo(): void {
    this.resources.logo().subscribe({
      next: (blob) => { this.logoUrl.set(URL.createObjectURL(blob)); },
      error: () => this.logoUrl.set(null),
    });
  }

  uploadFile(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file || this.uploading()) return;
    input.value = '';
    this.logoError.set(null);
    if (!file.type.startsWith('image/') || file.size > 2 * 1024 * 1024) {
      this.logoError.set('Оберіть зображення розміром до 2 МБ.'); return;
    }
    this.uploading.set(true);
    this.resources.uploadLogo(file).subscribe({
      next: () => { this.uploading.set(false); this.toast.show('Логотип завантажено', 'success'); this.loadLogo(); },
      error: (err) => { this.uploading.set(false); this.logoError.set(err.message || 'Помилка завантаження'); },
    });
  }

  deleteLogo(): void {
    this.confirm.confirm({ title: 'Видалити логотип', message: 'Видалити логотип?' }).subscribe((ok) => {
      if (!ok) return;
      this.resources.deleteLogo().subscribe({ next: () => { this.toast.show('Логотип видалено', 'success'); this.logoUrl.set(null); }, error: (err) => this.toast.show(err.message, 'error') });
    });
  }
}

@Component({
  selector: 'app-settings-branding',
  standalone: true,
  imports: [TPipe, CommonModule, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-branding">
      <h3 class="text-lg font-semibold text-slate-900 mb-4">{{ 'Брендинг' | t }}</h3>
      @if (logoError()) {
        <app-error-state [message]="logoError()!" [showRetry]="false" />
      }
      <div class="flex items-center gap-4">
        <div class="w-16 h-16 rounded-lg border border-slate-200 flex items-center justify-center overflow-hidden bg-slate-50">
          @if (logoUrl()) {
            <img [src]="logoUrl()" alt="Логотип" class="max-w-full max-h-full object-contain">
          } @else {
            <span class="text-2xl text-slate-300">V</span>
          }
        </div>
        <div class="flex gap-2">
          @if (uploading()) {
            <app-loading-state />
          } @else {
            <label class="px-3 py-1.5 text-sm bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 cursor-pointer">
              {{ (uploading() ? 'Завантаження...' : 'Завантажити') | t }}
              <input [disabled]="uploading()" type="file" accept="image/*" (change)="uploadFile($event)" class="hidden" data-testid="logo-upload">
            </label>
          }
          @if (logoUrl()) {
            <button (click)="deleteLogo()" class="px-3 py-1.5 text-sm text-red-600 hover:text-red-700 border border-red-200 rounded-lg" data-testid="logo-delete">{{ 'Видалити' | t }}</button>
          }
        </div>
      </div>
    </div>
  `,
})
export class BrandingSectionComponent extends BrandingSectionController {}

@Component({
  selector: "app-mc-settings-branding",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, LoadingStateComponent, ErrorStateComponent],
  templateUrl: "../../mc/settings/branding.component.html",
})
export class McBrandingSectionComponent extends BrandingSectionController {}
