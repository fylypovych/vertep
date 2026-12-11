import { brandEditorForm, brandEditorPayload } from '../../brands/brand-editor';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnInit, signal, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { Brand, Channel } from '../../core/models';
import { BrandChannelsComponent } from '../../brands/brand-channels.component';
import { BrandSharedContentComponent } from '../../brands/brand-shared-content.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { RemoteState } from '../../core/state/remote-state';

@Component({
  selector: 'app-mc-brands',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterModule, BrandChannelsComponent, BrandSharedContentComponent, LoadingStateComponent, ErrorStateComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="panel-page space-y-5" data-testid="brands-page">
      <div class="panel-page-heading flex items-center justify-between">
        <h2 class="text-xl font-semibold text-foreground">{{ 'Бренди' | t }}</h2>
        <button (click)="openEditor()" data-testid="create-brand-button" [disabled]="!canCreateBrand" [title]="(createBrandReason || 'Новий бренд') | t"
                class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">
          {{ 'Новий бренд' | t }}
        </button>
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadBrands()" />
      } @else if (brands().length === 0) {
        <div class="text-center text-muted-foreground py-10" data-testid="brands-empty">{{ 'Брендів не знайдено' | t }}</div>
      } @else {
        <div class="space-y-4">
          @for (brand of brands(); track brand.id) {
            <div class="panel-page-card bg-card rounded-xl border border-border p-5">
              <div class="flex items-center justify-between mb-3">
                <div>
                  <h3 class="text-lg font-semibold text-foreground">{{ brand.name }}</h3>
                  <p class="text-xs text-muted-foreground font-mono">{{ brand.id }}</p>
                </div>
                <div class="flex gap-2">
                  <button (click)="editBrand(brand)" [disabled]="!canUpdateBrand" [title]="(updateBrandReason || 'Редагувати') | t" class="text-sm text-primary hover:text-blue-700 font-medium disabled:opacity-40">{{ 'Редагувати' | t }}</button>
                  <button (click)="deleteBrand(brand)" [disabled]="!canDeleteBrand" [title]="(deleteBrandReason || 'Видалити') | t" class="text-sm text-destructive hover:text-red-700 font-medium disabled:opacity-40" data-testid="delete-brand-button">{{ 'Видалити' | t }}</button>
                </div>
              </div>
              <div class="text-sm text-muted-foreground mb-3">{{ (brand.enabled ? 'Активний' : 'Неактивний') | t }}</div>
              <app-brand-channels [brandId]="brand.id" [channels]="channelStates[brand.id]?.data() || []"
                [loading]="channelStates[brand.id]?.loading() || false" [error]="channelStates[brand.id]?.error() || null"
                (retry)="loadChannels(brand.id)" (channelAdded)="onChannelAdded($event)" (channelChanged)="loadChannels(brand.id)" />
              <app-brand-shared-content [brandId]="brand.id" />
            </div>
          }
        </div>
      }

      <!-- Brand Editor Modal -->
      <div *ngIf="showEditor()" data-testid="brand-editor-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
        <div class="bg-card rounded-xl p-6 w-full max-w-xl mx-4 max-h-[90vh] overflow-y-auto">
          <h3 class="text-lg font-semibold text-foreground mb-4">{{ (editingBrand() ? 'Редагувати бренд' : 'Новий бренд') | t }}</h3>
          <div class="space-y-4">
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">ID</label>
              <input [(ngModel)]="editorForm.id" [disabled]="!!editingBrand()" placeholder="{{ 'наприклад, my_brand' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm disabled:bg-muted">
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Назва' | t }}</label>
              <input [(ngModel)]="editorForm.name" placeholder="{{ 'Назва бренду' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm">
            </div>
            <div class="flex items-center gap-2">
              <input type="checkbox" [(ngModel)]="editorForm.enabled" id="brand-enabled">
              <label for="brand-enabled" class="text-sm text-slate-700">{{ 'Бренд активний' | t }}</label>
            </div>
            <div>
              <label for="brand-publication-policy" class="block text-sm font-medium text-slate-700 mb-1">{{ 'Режим публікації' | t }}</label>
              <select id="brand-publication-policy" [(ngModel)]="editorForm.publicationPolicy" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm">
                <option value="approval_required">{{ 'Після погодження' | t }}</option>
                <option value="automatic">{{ 'Автоматично' | t }}</option>
              </select>
            </div>
            <div>
              <label for="brand-watermark" class="block text-sm font-medium text-slate-700 mb-1">{{ 'Шлях до водяного знака на сервері' | t }}</label>
              <input id="brand-watermark" [(ngModel)]="editorForm.watermarkPath" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm">
            </div>
          </div>
          <div class="flex justify-end gap-2 mt-6">
            <button (click)="closeEditor()" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Скасувати' | t }}</button>
            <button (click)="saveBrand()" [disabled]="saving() || !canSaveBrand" [title]="(saveBrandReason || 'Зберегти') | t" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">{{ (saving() ? 'Збереження...' : 'Зберегти') | t }}</button>
          </div>
        </div>
      </div>
    </div>
  `,
})
export class McBrandsComponent implements OnInit {
  brands = signal<Brand[]>([]);
  loading = signal(false);
  error = signal<string | null>(null);
  saving = signal(false);
  showEditor = signal(false);
  editorForm = brandEditorForm();
  channelStates: Record<string, RemoteState<Channel[]>> = {};
  editingBrand = signal<Brand | null>(null);

  constructor(
    private resources: ResourcesApiService,
    private toast: ToastService,
    private confirm: ConfirmService,
    public policy: PolicyService,
  ) {}

  get canCreateBrand(): boolean { return this.policy.can('create_brand').allowed; }
  get createBrandReason(): string | null { return this.policy.disabledReason('create_brand'); }
  get canUpdateBrand(): boolean { return this.policy.can('update_brand').allowed; }
  get updateBrandReason(): string | null { return this.policy.disabledReason('update_brand'); }
  get canDeleteBrand(): boolean { return this.policy.can('delete_brand').allowed; }
  get deleteBrandReason(): string | null { return this.policy.disabledReason('delete_brand'); }
  get canSaveBrand(): boolean { return this.policy.can(this.editingBrand() ? 'update_brand' : 'create_brand').allowed; }
  get saveBrandReason(): string | null { return this.policy.disabledReason(this.editingBrand() ? 'update_brand' : 'create_brand'); }

  ngOnInit(): void {
    this.loadBrands();
  }

  loadBrands(): void {
    this.loading.set(true);
    this.error.set(null);
    this.resources.brands().subscribe({
      next: (brands) => {
        this.brands.set(brands);
        brands.forEach(b => this.loadChannels(b.id));
        this.loading.set(false);
      },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  loadChannels(brandId: string): void {
    const state = this.channelStates[brandId] ||= new RemoteState<Channel[]>([]);
    state.run(() => this.resources.channels(brandId), 'Не вдалося завантажити канали');
  }

  openEditor(): void {
    this.editingBrand.set(null);
    this.editorForm = brandEditorForm();
    this.showEditor.set(true);
  }

  editBrand(brand: Brand): void {
    this.editingBrand.set(brand);
    this.editorForm = brandEditorForm(brand);
    this.showEditor.set(true);
  }

  closeEditor(): void {
    this.showEditor.set(false);
    this.editingBrand.set(null);
    this.editorForm = brandEditorForm();
    this.saving.set(false);
  }

  saveBrand(): void {
    if (!this.canSaveBrand) return;
    if (!this.editorForm.id || !this.editorForm.name) {
      this.toast.show('ID та назва є обов\'язковими', 'error');
      return;
    }
    this.saving.set(true);
    const payload = brandEditorPayload(this.editorForm, this.editingBrand());

    if (this.editingBrand()) {
      this.resources.updateBrand(this.editorForm.id, payload).subscribe({
        next: () => {
          this.closeEditor();
          this.loadBrands();
          this.saving.set(false);
          this.toast.show('Бренд збережено', 'success');
        },
        error: (err) => { this.saving.set(false); this.toast.show(err.message || 'Помилка збереження', 'error'); },
      });
    } else {
      this.resources.createBrand(payload).subscribe({
        next: () => {
          this.closeEditor();
          this.loadBrands();
          this.saving.set(false);
          this.toast.show('Бренд створено', 'success');
        },
        error: (err) => { this.saving.set(false); this.toast.show(err.message || 'Помилка створення', 'error'); },
      });
    }
  }

  deleteBrand(brand: Brand): void {
    if (!this.canDeleteBrand) return;
    this.confirm.confirm({ title: 'Видалити бренд', message: `Ви впевнені, що хочете видалити бренд ${brand.name} (${brand.id})?` }).subscribe((ok) => {
      if (!ok) return;
      this.resources.deleteBrand(brand.id).subscribe({
        next: () => { this.loadBrands(); this.toast.show('Бренд видалено', 'success'); },
        error: (err) => this.toast.show(err.message || 'Помилка видалення', 'error'),
      });
    });
  }

  onChannelAdded(channel: Channel): void {
    const brandId = channel.brand_id;
    this.loadChannels(brandId);
  }
}
