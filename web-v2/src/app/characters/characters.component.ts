import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, OnDestroy, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { characterAvatarReference } from '../core/presentation';
import { panelRoutePrefix } from '../core/services/ui-version.service';
import { catchError, concatMap, from, Observable, of, tap, toArray } from 'rxjs';
import { CharacterReference, ResourcesApiService, ModuleCharacter, MigrationResult } from '../core/api/resources.api';
import { ToastService } from '../core/services/toast.service';
import { ConfirmService } from '../core/services/confirm.service';
import { PolicyService } from '../core/services/policy.service';
import { Brand, Character, CharacterForm } from '../core/models';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';

import { CharactersController } from './characters.controller';

@Component({
  selector: 'app-characters',
  standalone: true,
  host: { class: 'v3-paper-tokens block' },
  imports: [TPipe, CommonModule, FormsModule, RouterModule, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="panel-page space-y-5" data-testid="characters-page">
      <div class="panel-page-heading flex flex-wrap items-center justify-between gap-3">
        <div>
          <p class="text-xs font-semibold uppercase tracking-wider" style="color: var(--v3-text-subtle)">{{ 'Студія' | t }}</p>
          <h3 class="text-xl font-semibold" style="color: var(--v3-text)">{{ 'Персонажі' | t }}</h3>
        </div>
        <div class="flex items-center gap-2">
          @if (policy.can('admin_module_migrate').allowed) {
            <button (click)="runMigration()" data-testid="migrate-characters-button" class="v3-btn-secondary">{{ 'Міграція' | t }}</button>
          }
          <button (click)="openCreateModal()" data-testid="create-character-button" [disabled]="!canCreateCharacter" [title]="(createCharacterReason || 'Новий персонаж') | t" class="v3-btn-primary">
            + {{ 'Новий персонаж' | t }}
          </button>
        </div>
      </div>

      @if (policy.can('admin_module_migrate').allowed) {
        @for (id of pendingOwners(); track id) {
          <div class="flex flex-wrap items-center gap-3">
            <label>{{ id }}
              <select #owner class="v3-input">
                <option value="">{{ 'Оберіть бренд-власник' | t }}</option>
                @for (brand of brands(); track brand.id) {
                  @if (brand.enabled) { <option [value]="brand.id">{{ brand.name }}</option> }
                }
              </select>
            </label>
            <button type="button" class="v3-btn-secondary" (click)="runMigration(id, owner.value)">{{ 'Перенести' | t }}</button>
          </div>
        }
        @for (issue of migrationIssues(); track $index) { <p role="alert">{{ issue }}</p> }
      }

      <div class="panel-page-filters v3-paper-card p-4 flex flex-col md:flex-row gap-3">
        <input [(ngModel)]="search" (input)="onSearch()" data-testid="characters-search" placeholder="{{ 'Пошук за ім\\'ям або ID...' | t }}" class="v3-input flex-1">
        @if (brandFilters.length > 1) {
          <div class="flex flex-wrap items-center gap-1.5">
            <button type="button" (click)="selectBrand('')"
                    class="px-3 py-1.5 rounded-full text-xs font-medium border transition-colors"
                    [style.background-color]="selectedBrand === '' ? 'var(--v3-accent-soft)' : 'var(--v3-surface)'"
                    [style.color]="selectedBrand === '' ? 'var(--v3-accent)' : 'var(--v3-text-muted)'"
                    [style.border-color]="selectedBrand === '' ? 'transparent' : 'var(--v3-border-strong)'">
              {{ 'Усі бренди' | t }}
            </button>
            @for (b of brandFilters; track b) {
              <button type="button" (click)="selectBrand(b)"
                      class="px-3 py-1.5 rounded-full text-xs font-medium border transition-colors"
                      [style.background-color]="selectedBrand === b ? 'var(--v3-coral-soft)' : 'var(--v3-surface)'"
                      [style.color]="selectedBrand === b ? 'var(--v3-coral-ink)' : 'var(--v3-text-muted)'"
                      [style.border-color]="selectedBrand === b ? 'transparent' : 'var(--v3-border-strong)'">
                {{ b }}
              </button>
            }
          </div>
        }
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadCharacters()" />
      } @else {
        <div class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-5">
          @for (character of pagedCharacters; track character.id) {
            <article class="panel-page-card v3-paper-card overflow-hidden flex flex-col" [attr.data-testid]="'character-card-' + character.id">
              <div class="p-5 flex items-start gap-4 flex-1">
                <div class="w-14 h-14 rounded-2xl overflow-hidden flex items-center justify-center text-base font-bold flex-shrink-0 border"
                     style="background-color: var(--v3-coral-soft); border-color: var(--v3-border); color: var(--v3-coral-ink)">
                  @let avatar = avatarFor(character);
                  @if (avatar && !failedAvatars.has(avatar)) {
                    <img [src]="avatar" [alt]="character.name" (error)="failedAvatars.add(avatar)" class="w-full h-full object-cover">
                  } @else {
                    <span>{{ initialsFor(character) }}</span>
                  }
                </div>
                <div class="min-w-0 flex-1">
                  <div class="flex items-start justify-between gap-2">
                    <a [routerLink]="[panel + '/characters', character.id]" class="text-base font-semibold truncate hover:underline" style="color: var(--v3-text)">{{ character.name }}</a>
                    <span class="px-2 py-0.5 rounded-full text-[11px] font-medium flex-shrink-0"
                          [style.background-color]="isActive(character) ? 'var(--v3-accent-soft)' : 'var(--v3-chip)'"
                          [style.color]="isActive(character) ? 'var(--v3-accent)' : 'var(--v3-text-muted)'">
                      {{ (isActive(character) ? 'Активний' : 'Неактивний') | t }}
                    </span>
                  </div>
                  <p class="text-xs font-mono truncate mt-0.5" style="color: var(--v3-text-subtle)">{{ character.id }}</p>
                  <div class="flex flex-wrap items-center gap-1.5 mt-3">
                    <span class="px-2 py-0.5 rounded text-[11px] font-medium" style="background-color: var(--v3-sky-soft); color: var(--v3-sky-ink)">{{ (character.language || 'uk').toUpperCase() }}</span>
                    @if (character.owner_brand_id) {
                      <span class="px-2 py-0.5 rounded text-[11px] font-medium" style="background-color: var(--v3-coral-soft); color: var(--v3-coral-ink)">{{ character.owner_brand_id }}</span>
                    }
                    @if (character.voice.provider && character.voice.provider !== 'none') {
                      <span class="px-2 py-0.5 rounded text-[11px]" style="background-color: var(--v3-chip); color: var(--v3-text-muted)">{{ character.voice.provider }}</span>
                    }
                  </div>
                </div>
              </div>
              <div class="px-5 py-3 border-t flex flex-nowrap items-center gap-x-3 text-xs font-medium whitespace-nowrap"
                   style="border-color: var(--v3-border); background-color: var(--v3-surface-subtle)">
                <a [routerLink]="[panel + '/characters', character.id]" class="font-semibold hover:underline mr-auto" style="color: var(--v3-sky-ink)" data-testid="edit-character-button">{{ 'Редагувати' | t }}</a>
                @if (character.active !== false) {
                  <button (click)="deactivateCharacter(character.id!)" class="hover:underline" style="color: var(--v3-amber-ink)" data-testid="deactivate-character-button">{{ 'Деактивувати' | t }}</button>
                } @else {
                  <button (click)="activateCharacter(character.id!)" class="hover:underline" style="color: var(--v3-accent)" data-testid="activate-character-button">{{ 'Активувати' | t }}</button>
                }
                <button (click)="manageCollaborations(character)" class="hover:underline" style="color: var(--v3-text-muted)" data-testid="collaborations-button">{{ 'Співпраця' | t }}</button>
                <button (click)="deleteCharacter(character.id!)" [disabled]="!canDeleteCharacter" [title]="(deleteCharacterReason || 'Видалити') | t" class="hover:underline disabled:opacity-40" style="color: var(--v3-danger)" data-testid="delete-character-button">{{ 'Видалити' | t }}</button>
              </div>
            </article>
          } @empty {
            <div class="col-span-full v3-paper-card text-center py-8 text-sm" style="color: var(--v3-text-muted)" data-testid="characters-empty">{{ 'Персонажів не знайдено' | t }}</div>
          }
        </div>
        @if (pages > 1) {
          <div class="flex items-center justify-between">
            <button (click)="prevPage()" [disabled]="page === 1" class="v3-btn-secondary disabled:opacity-50">{{ 'Назад' | t }}</button>
            <span class="text-sm" style="color: var(--v3-text-muted)">{{ 'Сторінка' | t }} {{ page }} {{ 'з' | t }} {{ pages }}</span>
            <button (click)="nextPage()" [disabled]="page === pages" class="v3-btn-secondary disabled:opacity-50">{{ 'Вперед' | t }}</button>
          </div>
        }
      }
    </div>

    <!-- Character Form Modal -->
    <div *ngIf="showModal()" data-testid="character-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div class="v3-paper-card p-6 w-full max-w-2xl mx-4 max-h-[90vh] overflow-y-auto">
        <h3 class="text-lg font-semibold  mb-4">{{ (editingId ? 'Редагувати персонажа' : 'Новий персонаж') | t }}</h3>
        <div class="space-y-4 max-h-[70vh] overflow-y-auto">
          <!-- Base metadata -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Основна інформація' | t }}</h4>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Назва' | t }}</label>
                <input [(ngModel)]="form.name" data-testid="character-name-input" placeholder="{{ 'Наприклад, Дід Самогонщик' | t }}" class="v3-input">
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Системний ID' | t }}</label>
                <input [(ngModel)]="form.id" data-testid="character-id-input" [disabled]="!!editingId" placeholder="{{ 'автоматично згенерований ID' | t }}" class="v3-input">
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Мова' | t }}</label>
                <select [(ngModel)]="form.language" class="v3-input">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">{{ 'Англійська' | t }}</option>
                  <option value="pl">{{ 'Польська' | t }}</option>
                  <option value="de">{{ 'Німецька' | t }}</option>
                </select>
              </div>
              <div>
                  <label class="block text-sm font-medium  mb-1">{{ 'Власник (бренд)' | t }}</label>
                  @if (brands().length) {
                    <select [(ngModel)]="form.owner_brand_id" data-testid="character-owner-brand" class="v3-input">
                      @if (!form.owner_brand_id) { <option value="">{{ 'Оберіть бренд' | t }}</option> }
                      @if (form.owner_brand_id && !hasBrand(form.owner_brand_id)) {
                        <option [value]="form.owner_brand_id">{{ form.owner_brand_id }}</option>
                      }
                      @for (brand of brands(); track brand.id) {
                        <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                      }
                    </select>
                  } @else {
                    <input [(ngModel)]="form.owner_brand_id" data-testid="character-owner-brand" [placeholder]="'ID бренду' | t" class="v3-input">
                  }
                </div>

              <div class="flex items-end">
                <div class="flex items-center gap-2">
                  <input type="checkbox" [(ngModel)]="form.enabled" id="enabled">
                  <label for="enabled" class="text-sm ">{{ 'Персонаж увімкнений (legacy)' | t }}</label>
                </div>
              </div>
              <div class="flex items-end">
                  <div class="flex items-center gap-2">
                    <input type="checkbox" [(ngModel)]="form.active" id="active">
                    <label for="active" class="text-sm ">{{ 'Модуль активний' | t }}</label>
                  </div>
                </div>

            </div>
          </div>

          <!-- System prompt -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Системний промпт' | t }}</h4>
            <textarea [(ngModel)]="form.system_prompt" placeholder="{{ 'Опишіть стиль мовлення, характер, знання та обмеження персонажа.' | t }}" rows="6" class="v3-input resize-y"></textarea>
          </div>

          <!-- Reference images -->
          <div class="v3-paper-card p-3" data-testid="character-references">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Референси персонажа' | t }}</h4>
            <p class="text-sm opacity-70 mb-3">{{ 'Зразки зовнішності. Вони автоматично використовуються в кожній генерації зображень цього персонажа. До 5 файлів PNG, JPEG або WebP, кожен до 10 МБ.' | t }}</p>
            <div class="flex flex-wrap gap-3 mb-3">
              @for (item of references(); track item.filename) {
                <div class="relative w-24 h-24" data-testid="character-reference">
                  <img [src]="characterApi.characterReferenceUrl(editingId!, item.filename)" alt="Референс персонажа" class="w-24 h-24 object-cover rounded-lg border border-slate-200">
                  <button type="button" (click)="deleteReference(item.filename)" [disabled]="!canSaveCharacter" aria-label="{{ 'Видалити референс' | t }}" class="absolute top-1 right-1 w-6 h-6 rounded-full bg-white border border-slate-300 text-sm">×</button>
                </div>
              }
              @for (item of pendingReferences(); track item.url) {
                <div class="relative w-24 h-24" data-testid="character-reference-pending">
                  <img [src]="item.url" alt="Референс персонажа" class="w-24 h-24 object-cover rounded-lg border border-slate-200">
                  <button type="button" (click)="removePendingReference(item)" aria-label="{{ 'Прибрати референс' | t }}" class="absolute top-1 right-1 w-6 h-6 rounded-full bg-white border border-slate-300 text-sm">×</button>
                </div>
              }
            </div>
            <input type="file" accept="image/png,image/jpeg,image/webp" multiple data-testid="character-reference-input" [disabled]="!canSaveCharacter || saving()" (change)="addReferences($event)">
            @if (!editingId) {
              <p class="text-xs opacity-70 mt-2">{{ 'Зображення завантажаться після натискання «Зберегти».' | t }}</p>
            }
          </div>

          <!-- Voice config -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Налаштування голосу' | t }}</h4>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Провайдер' | t }}</label>
                <select [(ngModel)]="form.voice.provider" class="v3-input">
                  <option value="none">{{ 'Немає (тимчасово)' | t }}</option>
                  <option value="mock">{{ 'Mock (тест)' | t }}</option>
                  <option value="piper">Piper (MIT)</option>
                  <option value="kokoro">Kokoro (Apache-2.0)</option>
                </select>
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Мова' | t }}</label>
                <select [(ngModel)]="form.voice.language" class="v3-input">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">English</option>
                  <option value="pl">Polski</option>
                  <option value="de">Deutsch</option>
                </select>
              </div>
              <div class="md:col-span-2">
                <label class="block text-sm font-medium  mb-1">{{ 'Голос (voice ID)' | t }}</label>
                <input [(ngModel)]="form.voice.voice" placeholder="{{ 'наприклад, uk_Kyiv (або залиште порожнім для дефолту)' | t }}" class="v3-input">
              </div>
            </div>
          </div>

          <!-- Visual config -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Візуальний стиль' | t }}</h4>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Стиль' | t }}</label>
                <input [(ngModel)]="form.visual.style" placeholder="{{ 'наприклад, warm documentary illustration' | t }}" class="v3-input">
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Співвідношення сторін' | t }}</label>
                <select [(ngModel)]="form.visual.aspect_ratio" class="v3-input">
                  <option value="16:9">{{ '16:9 (YouTube, горизонтальне)' | t }}</option>
                  <option value="9:16">{{ '9:16 (Shorts/Reels/TikTok, вертикальне)' | t }}</option>
                  <option value="1:1">{{ '1:1 (квадратне)' | t }}</option>
                  <option value="4:3">4:3</option>
                </select>
              </div>
              <div class="md:col-span-2">
                <label class="block text-sm font-medium  mb-1">{{ 'Пресет виводу' | t }}</label>
                <select [(ngModel)]="form.visual.output_preset" class="v3-input">
                  <option value="youtube">YouTube (1080p/720p)</option>
                  <option value="shorts">YouTube Shorts</option>
                  <option value="tiktok">TikTok</option>
                  <option value="reels">Instagram Reels</option>
                </select>
              </div>
            </div>
          </div>

          <!-- Generation config -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Налаштування генерації' | t }}</h4>
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
              <div class="md:col-span-2">
                <label class="block text-sm font-medium  mb-1">{{ 'Шаблон генерації зображень' | t }}</label>
                <select [(ngModel)]="form.generation.workflow" data-testid="character-workflow" class="v3-input">
                  @if (!hasWorkflow(form.generation.workflow)) {
                    <option [value]="form.generation.workflow">{{ templateLabel(form.generation.workflow) | t }}</option>
                  }
                  @for (wf of workflows(); track wf.path) {
                    <option [value]="wf.path">{{ templateLabel(wf.path) | t }}</option>
                  }
                </select>
                <p class="text-xs opacity-70 mt-1">{{ 'Визначає формат і вигляд кадрів. Стандартний підходить для початку; якщо додано референси, вони врахуються автоматично.' | t }}</p>
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Мін. VRAM (МБ)' | t }}</label>
                <input type="number" [(ngModel)]="form.generation.min_vram_mb" min="0" step="512" placeholder="4096" class="v3-input">
              </div>
              <div>
                <label class="block text-sm font-medium  mb-1">{{ 'Макс. спроб' | t }}</label>
                <input type="number" [(ngModel)]="form.generation.max_retries" min="0" max="10" placeholder="3" class="v3-input">
              </div>
            </div>
          </div>

          <!-- Publishing config -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Публікація' | t }}</h4>
            <div class="flex items-center gap-2 mb-3">
              <input type="checkbox" [(ngModel)]="form.publishing.enabled" id="pub-enabled">
              <label for="pub-enabled" class="text-sm ">{{ 'Увімкнути автопублікацію' | t }}</label>
            </div>
            <div>
              <label class="block text-sm font-medium  mb-1">{{ 'Канали (через кому)' | t }}</label>
              <input [(ngModel)]="form.publishing.channels" placeholder="youtube,tiktok,facebook,instagram,threads,telegram" class="v3-input">
              <p class="text-xs opacity-70 mt-1">{{ 'Доступні: youtube, tiktok, facebook, instagram, threads, telegram' | t }}</p>
            </div>
          </div>

          <!-- Collaborations -->
          <div class="v3-paper-card p-3">
            <h4 class="text-xs font-medium opacity-70 mb-2">{{ 'Співпраця' | t }}</h4>
            @if (editingId) {
              <div class="space-y-2">
                <div *ngFor="let collab of collaborations()" class="flex items-center justify-between p-2 rounded">
                  <div>
                    <span class="font-medium">{{ collab }}</span>
                  </div>
                  <button (click)="removeCollaboration(collab)" class="text-sm text-red-600 hover:text-red-700">{{ 'Видалити' | t }}</button>
                </div>
                @if (collaborations().length === 0) {
                  <p class="text-sm opacity-70">{{ 'Співпраці немає' | t }}</p>
                }
                <div class="flex gap-2 mt-3">
                  <input [(ngModel)]="newCollabBrandId" list="character-brand-options" placeholder="ID бренду-партнера" class="v3-input flex-1">
                  <button (click)="addCollaboration()" class="v3-btn-secondary">{{ 'Додати' | t }}</button>
                </div>
              </div>
            } @else {
              <p class="text-sm opacity-70">{{ 'Збережіть персонажа, щоб керувати співпрацею' | t }}</p>
            }
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button (click)="closeModal()" class="v3-btn-secondary">{{ 'Скасувати' | t }}</button>
          <button (click)="saveCharacter()" [disabled]="saving() || !canSaveCharacter" [title]="(saveCharacterReason || 'Зберегти') | t" class="v3-btn-primary">{{ (saving() ? 'Збереження...' : 'Зберегти') | t }}</button>
        </div>
      </div>
    </div>

    <!-- Collaborations Modal -->
    <div *ngIf="showCollabModal()" data-testid="collaborations-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div class="v3-paper-card p-6 w-full max-w-md mx-4">
        <h3 class="text-lg font-semibold  mb-4">{{ 'Співпраця для персонажа' | t }}</h3>
        <div class="space-y-3">
          @for (collab of collaborations(); track collab) {
            <div class="flex items-center justify-between p-3 v3-paper-card">
              <div>
                <p class="font-medium">{{ collab }}</p>
              </div>
              <button (click)="removeCollaboration(collab)" class="text-sm text-red-600 hover:text-red-700">{{ 'Видалити' | t }}</button>
            </div>
          } @empty {
            <p class="text-sm opacity-70 text-center py-4">{{ 'Співпраці немає' | t }}</p>
          }
        </div>
        <div class="flex gap-2 mt-4">
          <input [(ngModel)]="newCollabBrandId" list="character-brand-options" placeholder="ID бренду-партнера" class="v3-input flex-1">
          <button (click)="addCollaboration()" class="v3-btn-secondary">{{ 'Додати' | t }}</button>
        </div>
        <div class="flex justify-end mt-4">
          <button (click)="showCollabModal.set(false)" class="v3-btn-secondary">{{ 'Закрити' | t }}</button>
        </div>
      </div>
    </div>
    <datalist id="character-brand-options">
      @for (brand of brands(); track brand.id) { <option [value]="brand.id">{{ brand.name }}</option> }
    </datalist>
  `,
})
export class CharactersComponent extends CharactersController {}
