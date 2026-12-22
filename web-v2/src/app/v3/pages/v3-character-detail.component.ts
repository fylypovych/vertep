import { ChangeDetectionStrategy, Component } from '@angular/core';
import { CommonModule } from '@angular/common';
import { CharacterMemoryComponent } from '../../shared/character-memory.component';
import { CharacterHistoryComponent } from '../../shared/character-history.component';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { EntityProfileLayoutComponent } from '../ui/entity-profile-layout.component';
import { PaperCardComponent } from '../ui/paper-card.component';
import { CharacterDetailController } from './character-detail.controller';

@Component({
  selector: 'app-v3-character-detail',
  standalone: true,
  imports: [
    CommonModule,
    CharacterMemoryComponent,
    CharacterHistoryComponent,
    FormsModule,
    RouterModule,
    TPipe,
    EntityProfileLayoutComponent,
    PaperCardComponent,
    LoadingStateComponent,
    ErrorStateComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'v3-paper-tokens block' },
  template: `
    <div class="space-y-5" [attr.data-testid]="tid('character-detail-page')">
      <div class="flex items-center justify-between gap-3">
        <a [routerLink]="panel + '/characters'" class="inline-flex items-center gap-1.5 text-sm font-medium hover:underline" style="color: var(--v3-accent)">
          ← {{ 'Назад до персонажів' | t }}
        </a>
        <div class="flex items-center gap-3">
          @if (isEdit()) {
            <button type="button" (click)="deleteCharacter()"
                    [disabled]="!canDelete" [title]="(deleteReason || 'Видалити') | t"
                    class="v3-btn-danger" [attr.data-testid]="tid('character-delete-btn')">
              {{ 'Видалити' | t }}
            </button>
          }
          <a [routerLink]="panel + '/characters'" class="v3-btn-secondary">{{ 'Скасувати' | t }}</a>
          <button type="button" (click)="save()"
                  [disabled]="loading() || saving() || !formId || !name || !canSave"
                  [title]="(saveReason || 'Зберегти') | t"
                  [attr.data-testid]="tid('character-save-btn')"
                  class="v3-btn-primary">
            {{ (saving() ? 'Збереження...' : (isEdit() ? 'Зберегти' : 'Створити')) | t }}
          </button>
        </div>
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="reload()" />
      } @else {
        @if (isEdit() && formId) {
          <div class="v3-paper-card flex gap-1.5 px-3 py-2" role="tablist">
            @for (item of visibleTabs(); track item.id) {
              <button type="button" role="tab" [attr.aria-selected]="tab() === item.id" (click)="tab.set(item.id)"
                      [attr.data-testid]="tid('character-tab-' + item.id)" [class]="tab() === item.id ? 'v3-btn-primary' : 'v3-btn-secondary'">{{ item.label | t }}</button>
            }
          </div>
          @if (tab() === 'memory') { <app-character-memory [characterId]="formId" [brandId]="ownerBrandId" /> }
          @if (tab() === 'history' && canReadHistory) { <app-character-history [characterId]="formId" /> }
        }
        <app-v3-entity-profile [hidden]="tab() !== 'profile'"
          [displayName]="name || 'Новий персонаж'"
          [subtitle]="formId ? '@' + formId : 'Новий запис'"
          [avatarUrl]="primaryAvatarUrl()"
          [statusLabel]="isActive ? 'Активний' : 'Неактивний'"
          [statusTone]="isActive ? 'ok' : 'muted'"
          accent="coral"
          [badges]="badges()"
          [stats]="stats()"
          [testId]="tid('character-profile')">

          <!-- Left extra card: Quick visual references preview -->
          <app-v3-paper-card profile-left-extra title="Референси персонажа" eyebrow="Зовнішність" [testId]="tid('character-refs-summary')">
            @if (isEdit()) {
              @if (references().length > 0) {
                <div class="grid grid-cols-3 gap-2 pt-1 mb-3">
                  @for (ref of references(); track ref.filename) {
                    <div class="min-w-0">
                      <div class="relative aspect-square rounded-lg overflow-hidden border" style="border-color: var(--v3-border)" [attr.data-testid]="tid('character-ref-thumb')">
                        <img [src]="referenceUrl(ref.filename)" [alt]="ref.filename" class="w-full h-full object-cover">
                        <button type="button" (click)="deleteReference(ref.filename)"
                                [disabled]="!canSave || saving()"
                                aria-label="{{ 'Видалити референс' | t }}"
                                class="absolute top-1 right-1 w-5 h-5 rounded-full bg-white/95 border text-xs leading-none flex items-center justify-center"
                                style="border-color: var(--v3-border-strong); color: var(--v3-text)">×</button>
                      </div>
                      @if (primaryReference() === ref.filename) {
                        <p class="mt-1 text-xs font-medium" style="color: var(--v3-accent)">{{ 'Головне зображення' | t }}</p>
                      } @else if (canSave) {
                        <button type="button" class="mt-1 text-xs font-medium hover:underline"
                                style="color: var(--v3-accent)" [disabled]="saving()"
                                [attr.data-testid]="tid('character-primary-') + ref.filename"
                                (click)="primaryReference.set(ref.filename)">{{ 'Зробити головним' | t }}</button>
                      }
                    </div>
                  }
                </div>
              } @else {
                <p class="text-xs py-2" style="color: var(--v3-text-subtle)">{{ 'Референси ще не завантажені' | t }}</p>
              }
              <input type="file" accept="image/png,image/jpeg,image/webp" multiple
                     [disabled]="!canSave || saving()"
                     (change)="uploadReferences($event)"
                     [attr.data-testid]="tid('character-reference-input')"
                     class="text-xs w-full">
            } @else {
              @if (pendingReferences().length > 0) {
                <ul class="text-xs pt-1 mb-3 space-y-1" style="color: var(--v3-text-muted)" [attr.data-testid]="tid('character-pending-refs')">
                  @for (file of pendingReferences(); track file.name) {
                    <li class="flex justify-between gap-2"><span class="truncate">{{ file.name }}</span>
                      <button type="button" (click)="removePendingReference(file)" aria-label="{{ 'Видалити референс' | t }}">×</button></li>
                  }
                </ul>
              } @else {
                <p class="text-xs py-2" style="color: var(--v3-text-subtle)">{{ 'Фото зовнішності персонажа: завантажаться під час збереження.' | t }}</p>
              }
              <input type="file" accept="image/png,image/jpeg,image/webp" multiple
                     [disabled]="!canSave || saving()"
                     (change)="addPendingReferences($event)"
                     [attr.data-testid]="tid('character-reference-input')"
                     class="text-xs w-full">
            }
          </app-v3-paper-card>

          <!-- Right column: Structured configuration sections -->
          <app-v3-paper-card title="Основна інформація" eyebrow="Профіль персонажа" [headerDivider]="true">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                  ID <span style="color: var(--v3-danger)">*</span>
                </label>
                <input [(ngModel)]="formId" [disabled]="isEdit()" [attr.data-testid]="tid('character-id')"
                       class="v3-input font-mono" placeholder="unicorns-narrator">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                  {{ 'Назва' | t }} <span style="color: var(--v3-danger)">*</span>
                </label>
                <input [(ngModel)]="name" [attr.data-testid]="tid('character-name')" class="v3-input">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                  {{ 'Мова' | t }}
                </label>
                <select [(ngModel)]="language" [attr.data-testid]="tid('character-language')" class="v3-input">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">English</option>
                  <option value="pl">Polski</option>
                  <option value="de">Deutsch</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                  {{ 'Власник (бренд)' | t }}
                </label>
                @if (brands().length) {
                  <!-- The Characters module never moves a character to another brand: the owner is set once. -->
                  <select [(ngModel)]="ownerBrandId" [disabled]="isEdit()" [attr.data-testid]="tid('character-brand')" class="v3-input">
                    @if (!ownerBrandId) { <option value="">{{ 'Оберіть бренд' | t }}</option> }
                    @if (ownerBrandId && !hasBrand(ownerBrandId)) {
                      <option [value]="ownerBrandId">{{ ownerBrandId }}</option>
                    }
                    @for (brand of brands(); track brand.id) {
                      <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                    }
                  </select>
                } @else {
                  <input [(ngModel)]="ownerBrandId" [disabled]="isEdit()" [attr.data-testid]="tid('character-brand')" class="v3-input font-mono" [placeholder]="'ID бренду' | t">
                }
                @if (isEdit()) {
                  <div class="mt-3 space-y-2" [attr.data-testid]="tid('character-brand-roster')">
                    <p class="text-sm font-semibold">{{ 'Прив’язки до брендів' | t }}</p>
                    @for (brand of linkedBrands(); track brand.id) {
                      <div class="flex flex-wrap items-center gap-2">
                        <a class="text-sm underline" [routerLink]="[panel + '/brands']">{{ brand.name }}</a>
                        @if (policy.can('update_brand', brand.id).allowed) {
                          <button type="button" class="rounded border px-2 py-1 text-xs disabled:opacity-50"
                                  [attr.data-testid]="tid('character-unlink-brand-' + brand.id)" [disabled]="savingBrandRoster()"
                                  (click)="updateBrandRoster(brand.id, false)">{{ 'Відв’язати' | t }}</button>
                        }
                      </div>
                    } @empty {
                      <p class="text-xs">{{ 'До інших брендів не прив’язано' | t }}</p>
                    }
                    @if (availableRosterBrands().length) {
                      <div class="flex flex-wrap gap-2">
                        <select [(ngModel)]="rosterBrandId" [disabled]="savingBrandRoster()"
                                [attr.aria-label]="'Оберіть бренд' | t" [attr.data-testid]="tid('character-brand-picker')"
                                class="rounded border border-border bg-card px-2 py-1 text-sm">
                          <option value="">{{ 'Оберіть бренд' | t }}</option>
                          @for (brand of availableRosterBrands(); track brand.id) {
                            <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                          }
                        </select>
                        <button type="button" class="rounded border px-2 py-1 text-sm disabled:opacity-50"
                                [disabled]="!rosterBrandId || savingBrandRoster()" [attr.data-testid]="tid('character-link-brand')"
                                (click)="updateBrandRoster(rosterBrandId, true)">{{ 'Прив’язати до бренду' | t }}</button>
                      </div>
                    }
                  </div>
                }
              </div>
              <div class="flex items-end pb-2">
                <label class="inline-flex items-center gap-2 text-sm cursor-pointer" style="color: var(--v3-text)">
                  <input type="checkbox" [(ngModel)]="enabled" [attr.data-testid]="tid('character-enabled')" class="rounded">
                  <span>{{ 'Персонаж увімкнений (legacy)' | t }}</span>
                </label>
              </div>
            </div>
          </app-v3-paper-card>

          <app-v3-paper-card title="Системний промпт" eyebrow="Сценарій і характер" [headerDivider]="true">
            <div class="pt-3">
              <textarea [(ngModel)]="systemPrompt" rows="6" [attr.data-testid]="tid('character-system-prompt')"
                        class="v3-input font-mono resize-y"
                        placeholder="{{ 'Опишіть стиль мовлення, характер, знання та обмеження персонажа.' | t }}"></textarea>
            </div>
          </app-v3-paper-card>

          <app-v3-paper-card title="Налаштування голосу" eyebrow="TTS" [headerDivider]="true">
            <div class="grid grid-cols-1 md:grid-cols-3 gap-4 pt-3">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Провайдер' | t }}</label>
                <select [(ngModel)]="voice.provider" class="v3-input">
                  <option value="none">{{ 'Немає (тимчасово)' | t }}</option>
                  <option value="mock">{{ 'Mock (тест)' | t }}</option>
                  <option value="piper">Piper (MIT)</option>
                  <option value="kokoro">Kokoro (Apache-2.0)</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Мова' | t }}</label>
                <select [(ngModel)]="voice.language" class="v3-input">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">English</option>
                  <option value="pl">Polski</option>
                  <option value="de">Deutsch</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Голос (voice ID)' | t }}</label>
                <input [(ngModel)]="voice.voice" class="v3-input" placeholder="uk_Kyiv">
              </div>
            </div>
          </app-v3-paper-card>

          <app-v3-paper-card title="Візуальний стиль і генерація" eyebrow="Медіаконвеєр" [headerDivider]="true">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Стиль' | t }}</label>
                <input [(ngModel)]="visual.style" class="v3-input" placeholder="warm documentary illustration">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Співвідношення сторін' | t }}</label>
                <select [(ngModel)]="visual.aspect_ratio" class="v3-input">
                  <option value="16:9">{{ '16:9 (YouTube, горизонтальне)' | t }}</option>
                  <option value="9:16">{{ '9:16 (Shorts/Reels/TikTok, вертикальне)' | t }}</option>
                  <option value="1:1">{{ '1:1 (квадратне)' | t }}</option>
                  <option value="4:3">4:3</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Пресет виводу' | t }}</label>
                <select [(ngModel)]="visual.output_preset" class="v3-input">
                  <option value="youtube">YouTube (1080p/720p)</option>
                  <option value="shorts">YouTube Shorts</option>
                  <option value="tiktok">TikTok</option>
                  <option value="reels">Instagram Reels</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Шаблон генерації зображень' | t }}</label>
                @if (workflows().length) {
                  <select [(ngModel)]="generation.workflow" [attr.data-testid]="tid('character-workflow')" class="v3-input">
                    @if (generation.workflow && !hasWorkflow(generation.workflow)) {
                      <option [value]="generation.workflow">{{ templateLabel(generation.workflow) | t }}</option>
                    }
                    @for (wf of workflows(); track wf.path) {
                      <option [value]="wf.path">{{ templateLabel(wf.path) | t }}</option>
                    }
                  </select>
                } @else {
                  <input [(ngModel)]="generation.workflow" [attr.data-testid]="tid('character-workflow')" class="v3-input font-mono" placeholder="workflows/image/demo.json">
                }
                <p class="text-xs mt-1" style="color: var(--v3-text-subtle)">{{ 'ComfyUI-шаблон із розділу «Шаблони обробки», яким генеруються кадри персонажа.' | t }}</p>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Мін. VRAM (МБ)' | t }}</label>
                <input type="number" [(ngModel)]="generation.min_vram_mb" min="0" step="512" class="v3-input">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Макс. спроб' | t }}</label>
                <input type="number" [(ngModel)]="generation.max_retries" min="0" max="10" class="v3-input">
              </div>
            </div>
          </app-v3-paper-card>

          <app-v3-paper-card title="Публікація" eyebrow="Канали" [headerDivider]="true">
            <div class="space-y-3 pt-3">
              <label class="inline-flex items-center gap-2 text-sm cursor-pointer" style="color: var(--v3-text)">
                <input type="checkbox" [(ngModel)]="publishing.enabled" class="rounded">
                <span>{{ 'Увімкнути автопублікацію' | t }}</span>
              </label>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Канали (через кому)' | t }}</label>
                <input [(ngModel)]="publishing.channels" class="v3-input" placeholder="youtube,tiktok,facebook,instagram,threads">
              </div>
            </div>
          </app-v3-paper-card>

        </app-v3-entity-profile>
      }
    </div>
  `,
})
export class V3CharacterDetailComponent extends CharacterDetailController {}
