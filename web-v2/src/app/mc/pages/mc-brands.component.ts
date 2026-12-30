import { ChangeDetectionStrategy, Component } from '@angular/core';
import { NgClass } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { BrandChannelsComponent } from '../../brands/brand-channels.component';
import { BrandSharedContentComponent } from '../../brands/brand-shared-content.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { MembersListCardComponent } from '../../v3/ui/members-list-card.component';
import { V3BrandsComponent } from '../../v3/pages/v3-brands.component';

@Component({
  selector: 'app-mc-brands',
  standalone: true,
  imports: [NgClass, FormsModule, RouterModule, TPipe, BrandChannelsComponent, BrandSharedContentComponent,
    LoadingStateComponent, ErrorStateComponent, MembersListCardComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'block' },
  styles: [`
    :host {
      --v3-text: hsl(var(--foreground));
      --v3-text-muted: hsl(var(--muted-foreground));
      --v3-text-subtle: hsl(var(--muted-foreground));
      --v3-border: hsl(var(--border));
      --v3-border-strong: hsl(var(--muted-foreground));
      --v3-amber: var(--mc-text-warning);
      --v3-danger: hsl(var(--destructive));
      --v3-sky-ink: var(--mc-text-info);
      --v3-sky-soft: hsl(var(--info) / .14);
      --v3-surface: hsl(var(--card));
      --v3-surface-subtle: hsl(var(--secondary));
      --v3-accent: hsl(var(--primary));
      --v3-accent-soft: hsl(var(--accent));
      --v3-chip: hsl(var(--secondary));
    }
    .mc-brand-primary, .mc-brand-secondary, .mc-brand-danger, .mc-brand-input {
      border: 1px solid hsl(var(--border));
      border-radius: .375rem;
      padding: .375rem .625rem;
      font-size: .8125rem;
    }
    .mc-brand-primary { background: hsl(var(--primary)); color: hsl(var(--primary-foreground)); }
    .mc-brand-secondary { background: hsl(var(--secondary)); color: hsl(var(--foreground)); }
    .mc-brand-danger { color: hsl(var(--destructive)); }
    .mc-brand-input { width: 100%; background: hsl(var(--card)); color: hsl(var(--foreground)); }
    .mc-brand-primary:enabled:hover, .mc-brand-secondary:not(:disabled):hover,
    .mc-brand-danger:enabled:hover { text-decoration: underline; }
    :is(button,input,select,a):focus-visible { outline: 2px solid hsl(var(--ring)); outline-offset: 2px; }
    :is(button,input,select):disabled { opacity: .5; cursor: not-allowed; }
  `],
  template: `
    <div class="panel-page space-y-3" [attr.data-testid]="tid('brands-page')">
      <div class="panel-page-heading flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0">
          <h1 class="text-xl font-semibold text-foreground">{{ 'Бренди' | t }}</h1>
          <p class="text-sm text-muted-foreground">{{ 'Візуальні матеріали, атрибути та пов’язані персонажі' | t }}</p>
        </div>
        <button type="button" (click)="openEditor()" [attr.data-testid]="tid('create-brand-button')"
                [disabled]="!canCreateBrand" [title]="(createBrandReason || 'Новий бренд') | t"
                class="mc-brand-primary">
          + {{ 'Новий бренд' | t }}
        </button>
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadAll()" />
      } @else if (brands().length === 0) {
        <div class="rounded-xl border border-border bg-card py-8 text-center text-sm text-muted-foreground"
             [attr.data-testid]="tid('brands-empty')">{{ 'Брендів не знайдено' | t }}</div>
      } @else {
        <div class="space-y-3">
          @for (brand of brands(); track brand.id) {
            <article class="panel-page-card rounded-xl border border-border bg-card" [attr.data-testid]="tid('brand-card-' + brand.id)">
              <header class="flex flex-wrap items-start justify-between gap-3 border-b border-border p-3 md:px-4">
                <div class="flex min-w-0 items-center gap-3">
                  @if (brandLogo(brand); as logo) {
                    <img [src]="logo" alt="" class="size-14 shrink-0 rounded-xl border border-border object-contain" [attr.data-testid]="tid('brand-logo-' + brand.id)">
                  } @else {
                  <div class="flex size-14 shrink-0 items-center justify-center rounded-xl border border-border bg-accent text-lg font-bold text-foreground" aria-hidden="true">{{ brand.name.slice(0, 2).toUpperCase() }}</div>
                  }
                  <div class="min-w-0">
                    <h3 class="break-words text-base font-semibold text-foreground">{{ brand.name }}</h3>
                    <p class="break-all font-mono text-xs text-muted-foreground">{{ brand.id }}</p>
                  </div>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                  <span class="px-2.5 py-0.5 rounded-full text-xs font-medium"
                        [ngClass]="brand.enabled ? 'bg-accent text-accent-foreground' : 'bg-secondary text-muted-foreground'">
                    {{ (brand.enabled ? 'Активний' : 'Неактивний') | t }}
                  </span>
                  <button type="button" (click)="editBrand(brand)" [disabled]="!canUpdateBrand"
                          class="mc-brand-secondary">{{ 'Редагувати' | t }}</button>
                  <button type="button" (click)="deleteBrand(brand)" [disabled]="!canDeleteBrand"
                          [attr.data-testid]="tid('delete-brand-button')"
                          class="mc-brand-danger">{{ 'Видалити' | t }}</button>
                </div>
              </header>

              <div class="grid min-w-0 grid-cols-1 gap-4 p-3 md:p-4 xl:grid-cols-12">
                <!-- Team Members column: Brand Characters + (for admin) Brand Moderators -->
                <div class="xl:col-span-5 min-w-0 space-y-3">
                  <div class="rounded-xl border border-border bg-secondary/30 p-3">
                    @if (charactersState.loading()) {
                      <app-loading-state />
                    } @else if (charactersState.failed()) {
                      <app-error-state data-testid="brand-characters-error" [message]="'Не вдалося завантажити персонажів' | t" (retry)="loadCharacters()" />
                    } @else {
                      <app-v3-members-list
                      title="Персонажі бренду"
                      emptyText="До цього бренду ще не прив'язано персонажів"
                      [items]="charactersForBrand(brand.id)"
                      [secondaryActionDisabled]="addingRosterCharacter()"
                      (secondaryActionClick)="removeRosterCharacter(brand, $event.id)"
                      [embedded]="true"
                      [testId]="tid('brand-characters-' + brand.id)" />
                    }
                    <div class="mt-3 flex flex-wrap items-center gap-2">
                      <button type="button" class="mc-brand-primary" [attr.data-testid]="tid('brand-add-character-' + brand.id)"
                              [disabled]="!policy.can('update_brand', brand.id).allowed || charactersState.loading() || charactersState.failed() || addingRosterCharacter()"
                              [attr.aria-expanded]="rosterBrand() === brand.id" (click)="toggleRoster(brand)">
                        {{ 'Додати наявного персонажа' | t }}
                      </button>
                      <a [routerLink]="[panel + '/characters', 'new']" [queryParams]="{ brand: brand.id }"
                         class="mc-brand-secondary inline-block" [attr.data-testid]="tid('brand-new-character-' + brand.id)">+ {{ 'Новий персонаж' | t }}</a>
                    </div>
                    @if (rosterBrand() === brand.id) {
                      @if (rosterCandidates(brand).length) {
                        <div class="mt-2 flex items-center gap-2">
                          <select class="mc-brand-input" [(ngModel)]="rosterCharacterId" [disabled]="addingRosterCharacter()"
                                  [attr.aria-label]="'Додати наявного персонажа' | t" [attr.data-testid]="tid('brand-character-picker-' + brand.id)">
                            <option value="">{{ 'Оберіть персонажа' | t }}</option>
                            @for (character of rosterCandidates(brand); track character.id) {
                              <option [value]="character.id">{{ character.name }} ({{ character.id }})</option>
                            }
                          </select>
                          <button type="button" class="mc-brand-primary" [disabled]="!rosterCharacterId || addingRosterCharacter()"
                                  [attr.data-testid]="tid('brand-confirm-character-' + brand.id)" (click)="addRosterCharacter(brand)">{{ 'Додати' | t }}</button>
                        </div>
                      } @else {
                        <p class="mt-2 text-sm text-muted-foreground">{{ 'Немає інших доступних персонажів' | t }}</p>
                      }
                    }
                  </div>

                  @if (isAdmin()) {
                    <div class="rounded-xl border border-border bg-secondary/30 p-3">
                      @if (usersState.loading()) {
                      <app-loading-state />
                    } @else if (usersState.failed()) {
                      <app-error-state data-testid="brand-moderators-error" [message]="'Не вдалося завантажити модераторів' | t" (retry)="loadUsers()" />
                    } @else {
                      <app-v3-members-list
                        title="Модератори бренду"
                        emptyText="Закріплених модераторів немає"
                        [items]="moderatorsForBrand(brand.id)"
                        [embedded]="true"
                        [testId]="tid('brand-moderators-' + brand.id)" />
                    }
                      @if (usersState.ready() && moderatorCandidates(brand.id).length) {
                        <div class="flex gap-2 mt-3">
                          <select #moderatorPick class="mc-brand-input flex-1 min-w-0 !py-1.5 text-sm" [attr.data-testid]="tid('brand-moderator-pick-' + brand.id)">
                            @for (u of moderatorCandidates(brand.id); track u.user) {
                              <option [value]="u.user">{{ u.display_name || u.user }}</option>
                            }
                          </select>
                          <button type="button" class="mc-brand-secondary" (click)="addModerator(brand.id, moderatorPick.value)">{{ 'Додати' | t }}</button>
                        </div>
                      }
                    </div>
                  }
                </div>

                <!-- Channels & Shared Content column -->
                <div class="xl:col-span-7 min-w-0 space-y-3">
                  <app-brand-channels
                    [brandId]="brand.id"
                    [channels]="channelStates[brand.id]?.data() || []"
                    [loading]="channelStates[brand.id]?.loading() || false"
                    [error]="channelStates[brand.id]?.error() || null"
                    (retry)="loadChannels(brand.id)"
                    (channelAdded)="loadChannels(brand.id)"
                    (channelChanged)="loadChannels(brand.id)" />
                  <app-brand-shared-content [brandId]="brand.id" />
                </div>
              </div>
            </article>
          }
        </div>
      }

      <!-- Brand Editor Modal -->
      @if (showEditor()) {
        <div [attr.data-testid]="tid('brand-editor-modal')" class="fixed inset-0 bg-black/45 flex items-center justify-center z-50 p-4">
          <div role="dialog" aria-modal="true" aria-labelledby="mc-brand-editor-title" class="w-full max-w-xl max-h-[90vh] overflow-y-auto rounded-xl border border-border bg-card p-4 md:p-5">
            <h3 id="mc-brand-editor-title" class="text-base font-semibold text-foreground mb-4">
              {{ (editingBrand() ? 'Редагувати бренд' : 'Новий бренд') | t }}
            </h3>
            <div class="space-y-4">
              @if (editingBrand()) {
                <div class="flex flex-wrap items-center gap-3">
                  @if (brandLogo(editingBrand()); as logo) {
                    <img [src]="logo" [alt]="'Зображення бренду' | t" class="size-14 rounded-xl border border-border object-contain">
                  }
                  <div class="min-w-0">
                    <label for="mc-brand-logo" class="block text-xs font-semibold uppercase tracking-wide mb-1.5 text-muted-foreground">{{ 'Зображення бренду' | t }}</label>
                    <input #logoFile id="mc-brand-logo" type="file" accept="image/png,image/jpeg,image/webp" class="mc-brand-input" data-testid="brand-logo-input"
                           [disabled]="saving()" (change)="pickLogo(logoFile)">
                    <p class="mt-1 text-xs text-muted-foreground">{{ 'PNG, JPEG або WebP до 2 МБ' | t }}</p>
                  </div>
                  @if (brandLogo(editingBrand())) {
                    <button type="button" class="mc-brand-danger" [disabled]="saving()" (click)="saveLogo(null)">{{ 'Прибрати зображення' | t }}</button>
                  }
                </div>
              }
              <div>
                <label for="mc-brand-id" class="block text-xs font-semibold uppercase tracking-wide mb-1.5 text-muted-foreground">ID</label>
                <input id="mc-brand-id" [(ngModel)]="editorForm.id" [disabled]="!!editingBrand()" class="mc-brand-input font-mono" placeholder="{{ 'наприклад, my_brand' | t }}">
              </div>
              <div>
                <label for="mc-brand-name" class="block text-xs font-semibold uppercase tracking-wide mb-1.5 text-muted-foreground">{{ 'Назва' | t }}</label>
                <input id="mc-brand-name" [(ngModel)]="editorForm.name" class="mc-brand-input" placeholder="{{ 'Назва бренду' | t }}">
              </div>
              <label class="inline-flex items-center gap-2 text-sm cursor-pointer text-foreground">
                <input type="checkbox" [(ngModel)]="editorForm.enabled" class="rounded">
                <span>{{ 'Бренд активний' | t }}</span>
              </label>
              <div>
                <label for="brand-publication-policy" class="block text-xs font-semibold uppercase tracking-wide mb-1.5 text-muted-foreground">{{ 'Режим публікації' | t }}</label>
                <select id="brand-publication-policy" [(ngModel)]="editorForm.publicationPolicy" class="mc-brand-input">
                  <option value="approval_required">{{ 'Після погодження' | t }}</option>
                  <option value="automatic">{{ 'Автоматично' | t }}</option>
                </select>
              </div>
              <div>
                <label for="brand-watermark" class="block text-xs font-semibold uppercase tracking-wide mb-1.5 text-muted-foreground">{{ 'Шлях до водяного знака на сервері' | t }}</label>
                <input id="brand-watermark" [(ngModel)]="editorForm.watermarkPath" class="mc-brand-input">
              </div>
            </div>
            <div class="flex justify-end gap-2 mt-6">
              <button type="button" (click)="closeEditor()" class="mc-brand-secondary">{{ 'Скасувати' | t }}</button>
              <button type="button" (click)="saveBrand()" [disabled]="saving() || !canSaveBrand" class="mc-brand-primary">
                {{ (saving() ? 'Збереження...' : 'Зберегти') | t }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
// The V3 implementation remains the single owner of Brands data and permissions.
export class McBrandsComponent extends V3BrandsComponent {}
