import { ChangeDetectionStrategy, Component, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { CharacterMemoryComponent } from '../../shared/character-memory.component';
import { CharacterHistoryComponent } from '../../shared/character-history.component';
import { FormsModule } from '@angular/forms';
import { CharacterVoiceComponent } from '../../shared/character-voice.component';
import { RouterModule } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { CharacterDetailController } from '../../v3/pages/character-detail.controller';

@Component({
  selector: 'app-mc-character-detail',
  standalone: true,
  imports: [
    CharacterVoiceComponent,
    CommonModule,
    CharacterMemoryComponent,
    CharacterHistoryComponent,
    FormsModule,
    RouterModule,
    TPipe,
    LoadingStateComponent,
    ErrorStateComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="space-y-3" [attr.data-testid]="tid('character-detail-page')">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <a [routerLink]="panel + '/characters'" class="inline-flex items-center gap-1.5 text-sm font-medium hover:underline" style="color: hsl(var(--primary))">
          ← {{ 'Назад до персонажів' | t }}
        </a>
        <div class="flex flex-wrap items-center gap-3">
          @if (isEdit()) {
            <button type="button" (click)="deleteCharacter()"
                    [disabled]="!canDelete" [title]="(deleteReason || 'Видалити') | t"
                    class="rounded-md border border-destructive/25 bg-destructive/10 px-3 py-1.5 text-sm text-destructive disabled:opacity-50" [attr.data-testid]="tid('character-delete-btn')">
              {{ 'Видалити' | t }}
            </button>
          }
          <a [routerLink]="panel + '/characters'" class="rounded-md border border-border bg-secondary px-3 py-1.5 text-sm text-foreground">{{ 'Скасувати' | t }}</a>
          <button type="button" (click)="save()"
                  [disabled]="loading() || saving() || !formId || !name || !canSave"
                  [title]="(saveReason || 'Зберегти') | t"
                  [attr.data-testid]="tid('character-save-btn')"
                  class="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50">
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
          <div class="flex flex-wrap gap-2 rounded-xl border border-border bg-card p-1.5" role="tablist">
            @for (item of visibleTabs(); track item.id) {
              <button type="button" role="tab" [attr.aria-selected]="tab() === item.id" (click)="tab.set(item.id)"
                      [attr.data-testid]="tid('character-tab-' + item.id)" [class]="tab() === item.id ? 'rounded-lg bg-accent px-3 py-2 text-sm font-semibold text-foreground' : 'rounded-lg px-3 py-2 text-sm text-muted-foreground hover:bg-secondary hover:text-foreground'">{{ item.label | t }}</button>
            }
          </div>
          @if (tab() === 'memory') { <app-character-memory [characterId]="formId" [brandId]="ownerBrandId" /> }
          @if (tab() === 'history' && canReadHistory) { <app-character-history [characterId]="formId" /> }
        }
        <div class="grid min-w-0 items-start gap-3 lg:grid-cols-12" [hidden]="tab() !== 'profile' && tab() !== 'references'" [attr.data-testid]="tid('character-profile')">
          <aside class="min-w-0 space-y-3" [ngClass]="tab() === 'references' ? 'lg:col-span-12' : 'lg:col-span-4'">
            <section class="rounded-xl border border-border bg-card p-3 md:p-4" data-testid="v3-profile-identity-card" [hidden]="tab() === 'references'">
              <div class="flex min-w-0 flex-col gap-3">
                <div class="flex aspect-[4/3] w-full items-center justify-center overflow-hidden rounded-xl border border-border bg-secondary text-4xl font-semibold">
                  @if (primaryAvatarUrl(); as url) {
                    @if (failedAvatarUrl() !== url) {
                      <img [src]="url" [alt]="name" (error)="failedAvatarUrl.set(url)" class="size-full object-cover" data-testid="v3-profile-avatar-img">
                    } @else {
                      <span data-testid="v3-profile-avatar-initials">{{ initialsForProfile() }}</span>
                    }
                  } @else {
                    <span data-testid="v3-profile-avatar-initials">{{ initialsForProfile() }}</span>
                  }
                </div>
                <div class="min-w-0 flex-1">
                  <h2 class="break-words text-sm font-semibold text-foreground" data-testid="v3-profile-title">{{ (name || 'Новий персонаж') | t }}</h2>
                  <p class="break-all font-mono text-xs text-muted-foreground" data-testid="v3-profile-subtitle">{{ (formId ? '@' + formId : 'Новий запис') | t }}</p>
                </div>
                <span class="rounded-md border border-border bg-secondary px-2 py-1 text-xs"
                      [class.text-success]="isActive" [class.text-muted-foreground]="!isActive" data-testid="v3-profile-status">
                  {{ (isActive ? 'Активний' : 'Неактивний') | t }}
                </span>
              </div>
              @if (badges().length) {
                <div class="mt-3 flex flex-wrap gap-1.5">
                  @for (badge of badges(); track badge.label) {
                    <span class="rounded-md border border-border bg-secondary px-2 py-0.5 text-xs text-muted-foreground"
                          [class.text-success]="badge.tone === 'emerald'" [class.text-info]="badge.tone === 'sky'"
                          [class.text-warning]="badge.tone === 'amber' || badge.tone === 'coral'">{{ badge.label | t }}</span>
                  }
                </div>
              }
              @if (stats().length) {
                <dl class="mt-3 grid grid-cols-2 gap-2 border-t border-border pt-3" data-testid="v3-profile-stats">
                  @for (stat of stats(); track stat.label) {
                    <div class="min-w-0">
                      <dt class="text-xs text-muted-foreground">{{ stat.label | t }}</dt>
                      <dd class="break-words font-mono text-xs font-medium text-foreground">{{ stat.value | t }}</dd>
                    </div>
                  }
                </dl>
              }
            </section>

          <!-- Own tab for an existing character; a new one has no tabs yet. -->
          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4" [hidden]="isEdit() && tab() !== 'references'" [attr.data-testid]="tid('character-refs-summary')">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'Зовнішність' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Референси персонажа' | t }}</h3>
            </header>
            @if (isEdit()) {
              @if (references().length > 0) {
                <div class="grid grid-cols-3 gap-2 pt-3 mb-3" [ngClass]="tab() === 'references' ? 'md:grid-cols-4 xl:grid-cols-5' : ''">
                  @for (ref of references(); track ref.filename) {
                    <div class="min-w-0">
                      <div class="relative aspect-square rounded-lg overflow-hidden border" style="border-color: hsl(var(--border))" [attr.data-testid]="tid('character-ref-thumb')">
                        <img [src]="referenceUrl(ref.filename)" [alt]="ref.filename" class="w-full h-full object-cover">
                        <button type="button" (click)="deleteReference(ref.filename)"
                                [disabled]="!canSave || saving()"
                                aria-label="{{ 'Видалити референс' | t }}"
                                class="absolute top-1 right-1 w-5 h-5 rounded-full bg-card border text-xs leading-none flex items-center justify-center"
                                style="border-color: hsl(var(--border)); color: hsl(var(--foreground))">×</button>
                      </div>
                      @if (primaryReference() === ref.filename) {
                        <p class="mt-1 text-xs font-medium" style="color: hsl(var(--primary))">{{ 'Головне зображення' | t }}</p>
                      } @else if (canSave) {
                        <button type="button" class="mt-1 text-xs font-medium hover:underline"
                                style="color: hsl(var(--primary))" [disabled]="saving()"
                                [attr.data-testid]="tid('character-primary-') + ref.filename"
                                (click)="primaryReference.set(ref.filename)">{{ 'Зробити головним' | t }}</button>
                      }
                    </div>
                  }
                </div>
              } @else {
                <p class="text-xs py-2" style="color: hsl(var(--muted-foreground))">{{ 'Референси ще не завантажені' | t }}</p>
              }
              <input type="file" accept="image/png,image/jpeg,image/webp" multiple
                     [disabled]="!canSave || saving()"
                     (change)="uploadReferences($event)"
                     [attr.data-testid]="tid('character-reference-input')"
                     class="text-xs w-full">
            } @else {
              @if (pendingReferences().length > 0) {
                <ul class="text-xs pt-1 mb-3 space-y-1" style="color: hsl(var(--muted-foreground))" [attr.data-testid]="tid('character-pending-refs')">
                  @for (file of pendingReferences(); track file.name) {
                    <li class="flex justify-between gap-2"><span class="truncate">{{ file.name }}</span>
                      <button type="button" (click)="removePendingReference(file)" aria-label="{{ 'Видалити референс' | t }}">×</button></li>
                  }
                </ul>
              } @else {
                <p class="text-xs py-2" style="color: hsl(var(--muted-foreground))">{{ 'Фото зовнішності персонажа: завантажаться під час збереження.' | t }}</p>
              }
              <input type="file" accept="image/png,image/jpeg,image/webp" multiple
                     [disabled]="!canSave || saving()"
                     (change)="addPendingReferences($event)"
                     [attr.data-testid]="tid('character-reference-input')"
                     class="text-xs w-full">
            }
          </section>

          @if (isEdit() && sprites(); as current) {
            <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4" [hidden]="tab() !== 'references'" data-testid="mc-character-sprites">
              <header class="border-b border-border pb-2">
                <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Virtual Studio</p>
                <h3 class="text-sm font-semibold text-foreground">{{ 'Спрайти персонажа' | t }}</h3>
              </header>
              <div class="grid max-w-lg grid-cols-2 gap-3 pt-3">
                @for (kind of spriteKinds; track kind.id) {
                  <div class="min-w-0" [attr.data-testid]="'mc-character-sprite-' + kind.id">
                    <p class="text-xs font-semibold text-foreground">{{ kind.label | t }}</p>
                    <div class="relative my-2 aspect-square rounded-lg overflow-hidden border border-border flex items-center justify-center">
                      @if (current[kind.id]; as filename) {
                        <img [src]="referenceUrl(filename)" [alt]="kind.label | t" class="w-full h-full object-contain">
                        <button type="button" (click)="deleteSprite(kind.id, filename)" [disabled]="!canSave || saving()"
                                [attr.aria-label]="('Видалити спрайт' | t) + ': ' + (kind.label | t)"
                                class="absolute top-1 right-1 w-5 h-5 rounded-full bg-card border border-border text-foreground text-xs leading-none flex items-center justify-center">×</button>
                      } @else {
                        <span class="text-xs text-muted-foreground">{{ 'Не завантажено' | t }}</span>
                      }
                    </div>
                    <p class="mb-2 text-xs text-muted-foreground">{{ kind.hint | t }}</p>
                    <!-- The native field truncates its file name here; the picture above already shows the state. -->
                    <label class="relative flex min-h-9 items-center justify-center rounded-md border border-border px-2 text-xs font-medium text-foreground focus-within:ring-2 focus-within:ring-ring"
                           [class.cursor-pointer]="canSave && !saving()" [class.opacity-50]="!canSave || saving()">
                      {{ 'Вибрати файл' | t }}
                      <input type="file" class="sr-only" [accept]="kind.accept" [disabled]="!canSave || saving()"
                             (change)="uploadSprite(kind.id, $event)" [attr.aria-label]="('Вибрати файл' | t) + ': ' + (kind.label | t)">
                    </label>
                  </div>
                }
              </div>
            </section>
          }

          </aside>
          <div class="min-w-0 space-y-3 lg:col-span-8" [hidden]="tab() === 'references'">
          <!-- Right column: Structured configuration sections -->
          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'Профіль персонажа' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Основна інформація' | t }}</h3>
            </header>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                  ID <span style="color: var(--mc-text-destructive)">*</span>
                </label>
                <input [(ngModel)]="formId" [disabled]="isEdit()" [attr.data-testid]="tid('character-id')"
                       class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60 font-mono" placeholder="unicorns-narrator">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                  {{ 'Назва' | t }} <span style="color: var(--mc-text-destructive)">*</span>
                </label>
                <input [(ngModel)]="name" [attr.data-testid]="tid('character-name')" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                  {{ 'Мова' | t }}
                </label>
                <select [(ngModel)]="language" [attr.data-testid]="tid('character-language')" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">English</option>
                  <option value="pl">Polski</option>
                  <option value="de">Deutsch</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                  {{ 'Власник (бренд)' | t }}
                </label>
                @if (brands().length) {
                  <!-- The Characters module never moves a character to another brand: the owner is set once. -->
                  <select [(ngModel)]="ownerBrandId" [disabled]="isEdit()" [attr.data-testid]="tid('character-brand')" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                    @if (!ownerBrandId) { <option value="">{{ 'Оберіть бренд' | t }}</option> }
                    @if (ownerBrandId && !hasBrand(ownerBrandId)) {
                      <option [value]="ownerBrandId">{{ ownerBrandId }}</option>
                    }
                    @for (brand of brands(); track brand.id) {
                      <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                    }
                  </select>
                } @else {
                  <input [(ngModel)]="ownerBrandId" [disabled]="isEdit()" [attr.data-testid]="tid('character-brand')" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60 font-mono" [placeholder]="'ID бренду' | t">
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
                <label class="inline-flex items-center gap-2 text-sm cursor-pointer" style="color: hsl(var(--foreground))">
                  <input type="checkbox" [(ngModel)]="enabled" [attr.data-testid]="tid('character-enabled')" class="rounded">
                  <span>{{ 'Персонаж увімкнений (legacy)' | t }}</span>
                </label>
              </div>
            </div>
          </section>

          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'Сценарій і характер' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Системний промпт' | t }}</h3>
            </header>
            <div class="pt-3">
              <textarea [(ngModel)]="systemPrompt" rows="6" [attr.data-testid]="tid('character-system-prompt')"
                        class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60 font-mono resize-y"
                        placeholder="{{ 'Опишіть стиль мовлення, характер, знання та обмеження персонажа.' | t }}"></textarea>
            </div>
          </section>

          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'TTS' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Налаштування голосу' | t }}</h3>
            </header>
            <div class="grid grid-cols-1 md:grid-cols-3 gap-4 pt-3">
              <app-character-voice [(voice)]="voice" />
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Провайдер' | t }}</label>
                <select [(ngModel)]="voice.provider" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                  <option value="none">{{ 'Немає (тимчасово)' | t }}</option>
                  <option value="mock">{{ 'Mock (тест)' | t }}</option>
                  <option value="holos">HolosTTS (MIT)</option>
                  <option value="piper">Piper (MIT)</option>
                  <option value="kokoro">Kokoro (Apache-2.0)</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Мова' | t }}</label>
                <select [(ngModel)]="voice.language" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                  <option value="uk">{{ 'Українська' | t }}</option>
                  <option value="en">English</option>
                  <option value="pl">Polski</option>
                  <option value="de">Deutsch</option>
                </select>
              </div>
            </div>
          </section>

          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'Медіаконвеєр' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Візуальний стиль і генерація' | t }}</h3>
            </header>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Стиль' | t }}</label>
                <input [(ngModel)]="visual.style" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60" placeholder="warm documentary illustration">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Співвідношення сторін' | t }}</label>
                <select [(ngModel)]="visual.aspect_ratio" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                  <option value="16:9">{{ '16:9 (YouTube, горизонтальне)' | t }}</option>
                  <option value="9:16">{{ '9:16 (Shorts/Reels/TikTok, вертикальне)' | t }}</option>
                  <option value="1:1">{{ '1:1 (квадратне)' | t }}</option>
                  <option value="4:3">4:3</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Пресет виводу' | t }}</label>
                <select [(ngModel)]="visual.output_preset" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
                  <option value="youtube">YouTube (1080p/720p)</option>
                  <option value="shorts">YouTube Shorts</option>
                  <option value="tiktok">TikTok</option>
                  <option value="reels">Instagram Reels</option>
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Шаблон генерації зображень' | t }}</label>
                <select [(ngModel)]="generation.image_workflow" [attr.data-testid]="tid('character-workflow')" class="w-full rounded-md border border-border bg-card px-2 py-1.5 text-sm">
                  <option [ngValue]="undefined">{{ templateLabel(generation.workflow || 'workflows/image/demo.json') | t }}</option>
                  @if (generation.image_workflow && !hasWorkflow(generation.image_workflow)) {
                    <option [value]="generation.image_workflow">{{ generation.image_workflow }}</option>
                  }
                  @for (wf of workflows(); track wf.path) {
                    @if (wf.type === 'image' && (wf.path !== (generation.workflow || 'workflows/image/demo.json') || !!generation.image_workflow)) {
                      <option [value]="wf.path">{{ templateLabel(wf.path || '') | t }}{{ (wf.meta?.origin === 'comfyui' && !wf.meta?.verified ? ' · Неперевірений' : '') | t }}{{ (wf.meta?.origin === 'comfyui' && !wf.meta?.supports_reference ? ' · Без референсу' : '') | t }}</option>
                    }
                  }
                </select>
                <label class="block text-xs font-medium mt-3 mb-1">{{ 'Шаблон генерації відео' | t }}</label>
                <select [(ngModel)]="generation.video_workflow" data-testid="character-video-workflow" class="w-full rounded-md border border-border bg-card px-2 py-1.5 text-sm">
                  <option [ngValue]="undefined">{{ 'Стандартний шаблон відео' | t }}</option>
                  @if (generation.video_workflow && !hasWorkflow(generation.video_workflow)) {
                    <option [value]="generation.video_workflow">{{ generation.video_workflow }}</option>
                  }
                  @for (wf of workflows(); track wf.path) {
                    @if (wf.type === 'video') {
                      <option [value]="wf.path">{{ templateLabel(wf.path || '') | t }}{{ (wf.meta?.origin === 'comfyui' && !wf.meta?.verified ? ' · Неперевірений' : '') | t }}</option>
                    }
                  }
                </select>
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Мін. VRAM (МБ)' | t }}</label>
                <input type="number" [(ngModel)]="generation.min_vram_mb" min="0" step="512" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Макс. спроб' | t }}</label>
                <input type="number" [(ngModel)]="generation.max_retries" min="0" max="10" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60">
              </div>
            </div>
          </section>

          <section class="min-w-0 rounded-xl border border-border bg-card p-3 md:p-4">
            <header class="border-b border-border pb-2">
              <p class="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{{ 'Канали' | t }}</p>
              <h3 class="text-sm font-semibold text-foreground">{{ 'Публікація' | t }}</h3>
            </header>
            <div class="space-y-3 pt-3">
              <label class="inline-flex items-center gap-2 text-sm cursor-pointer" style="color: hsl(var(--foreground))">
                <input type="checkbox" [(ngModel)]="publishing.enabled" class="rounded">
                <span>{{ 'Увімкнути автопублікацію' | t }}</span>
              </label>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">{{ 'Канали (через кому)' | t }}</label>
                <input [(ngModel)]="publishing.channels" class="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground disabled:opacity-60" placeholder="youtube,tiktok,facebook,instagram,threads">
              </div>
            </div>
          </section>

          </div>
        </div>
      }
    </div>
  `,
})
export class McCharacterDetailComponent extends CharacterDetailController {
  readonly failedAvatarUrl = signal<string | null>(null);
  override visibleTabs() {
    return this.tabs.filter(item => item.id !== 'history' || (this.useModuleApi() && this.canReadHistory));
  }

  protected readonly spriteKinds = [
    { id: 'static', label: 'Статичний', hint: 'Коли персонаж відпочиває. PNG, JPEG або WebP.', accept: 'image/png,image/jpeg,image/webp' },
    { id: 'dynamic', label: 'Динамічний', hint: 'Коли персонаж працює. Анімований GIF, WebP або PNG.', accept: 'image/gif,image/webp,image/png,image/apng' },
  ] as const;

  initialsForProfile(): string {
    const words = this.name.trim().split(/\s+/).filter(Boolean);
    return (words.length > 1 ? words[0][0] + words[1][0] : words[0]?.slice(0, 2) || 'V').toUpperCase();
  }
}
