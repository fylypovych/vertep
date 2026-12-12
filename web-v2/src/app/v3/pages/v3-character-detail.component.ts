import { ChangeDetectionStrategy, Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterModule } from '@angular/router';
import { forkJoin, Observable, of } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { TPipe } from '../../core/i18n/t.pipe';
import { characterAvatarReference } from '../../core/presentation';
import { CharacterReference, ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { CanComponentDeactivate } from '../../core/services/unsaved-guard.service';
import { panelRoutePrefix, panelTestId } from '../../core/services/ui-version.service';
import {
  Character,
  CharacterGeneration,
  CharacterPublishing,
  CharacterVisual,
  CharacterVoice,
  Brand,
  Workflow,
} from '../../core/models';
import { EntityProfileLayoutComponent, ProfileBadge, ProfileStat } from '../ui/entity-profile-layout.component';
import { PaperCardComponent } from '../ui/paper-card.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

@Component({
  selector: 'app-v3-character-detail',
  standalone: true,
  imports: [
    CommonModule,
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
        <app-v3-entity-profile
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
                    @if (ownerBrandId && !hasBrand(ownerBrandId)) {
                      <option [value]="ownerBrandId">{{ ownerBrandId }}</option>
                    }
                    @for (brand of brands(); track brand.id) {
                      <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                    }
                  </select>
                } @else {
                  <input [(ngModel)]="ownerBrandId" [disabled]="isEdit()" [attr.data-testid]="tid('character-brand')" class="v3-input font-mono" placeholder="vertep">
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
                      <option [value]="generation.workflow">{{ generation.workflow }}</option>
                    }
                    @for (wf of workflows(); track wf.path) {
                      <option [value]="wf.path">{{ wf.type }} / {{ wf.name }}</option>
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
export class V3CharacterDetailComponent implements OnInit, CanComponentDeactivate {
  loading = signal(true);
  error = signal<string | null>(null);
  saving = signal(false);
  isEdit = signal(false);
  useModuleApi = signal(false);
  references = signal<CharacterReference[]>([]);
  primaryReference = signal<string | undefined>(undefined);
  /** Picked before the first save: the module accepts references only for an existing character. */
  pendingReferences = signal<File[]>([]);
  brands = signal<Brand[]>([]);
  workflows = signal<Workflow[]>([]);
  hasBrand(id: string): boolean { return this.brands().some(b => b.id === id); }
  hasWorkflow(path: string): boolean { return this.workflows().some(w => w.path === path); }

  formId = '';
  name = '';
  language = 'uk';
  ownerBrandId = '';
  enabled = true;
  /** Module activation status; the list card shows the same value. */
  active: boolean | undefined;
  workflow = '';
  systemPrompt = '';
  voice: CharacterVoice = { provider: 'none', voice: '' };
  visual: CharacterVisual = { style: '', aspect_ratio: '16:9', output_preset: 'youtube' };
  generation: CharacterGeneration = { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 };
  publishing: CharacterPublishing = { enabled: false, channels: '' };
  private originalSnapshot = '';

  primaryAvatarUrl = computed(() => {
    const filename = characterAvatarReference(this.references(), this.primaryReference());
    return filename && this.formId ? this.referenceUrl(filename) : null;
  });

  badges = computed<ProfileBadge[]>(() => {
    const list: ProfileBadge[] = [{ label: (this.language || 'uk').toUpperCase(), tone: 'sky' }];
    if (this.ownerBrandId) list.push({ label: this.ownerBrandId, tone: 'coral' });
    if (this.voice.provider && this.voice.provider !== 'none') list.push({ label: this.voice.provider, tone: 'slate' });
    return list;
  });

  stats = computed<ProfileStat[]>(() => [
    { label: 'Мова', value: (this.language || 'uk').toUpperCase() },
    { label: 'Голос', value: this.voice.provider || 'none' },
    { label: 'Референси', value: String(this.references().length) },
  ]);

  constructor(
    private route: ActivatedRoute,
    private router: Router,
    readonly resources: ResourcesApiService,
    private toast: ToastService,
    private confirm: ConfirmService,
    public policy: PolicyService,
  ) {}

  /** Shared by v3, v2 and MC: links and test ids follow the panel it is open in. */
  get panel(): string { return panelRoutePrefix(this.router.url); }
  tid(id: string): string { return panelTestId(this.router.url, id); }

  get canSave(): boolean { return this.policy.can(this.isEdit() ? 'update_character' : 'create_character').allowed; }
  get saveReason(): string | null { return this.policy.disabledReason(this.isEdit() ? 'update_character' : 'create_character'); }
  get canDelete(): boolean { return this.policy.can('delete_character').allowed; }
  get deleteReason(): string | null { return this.policy.disabledReason('delete_character'); }

  ngOnInit(): void {
    this.resources.brands().subscribe({ next: brands => this.brands.set(brands), error: () => this.brands.set([]) });
    this.resources.workflows().subscribe({
      next: items => this.workflows.set(items.filter(w => w.path && w.valid !== false && ['image', 'character'].includes(w.type || ''))),
      error: () => this.workflows.set([]),
    });
    this.reload();
  }

  reload(): void {
    const id = this.route.snapshot.paramMap.get('id');
    if (id && id !== 'new') {
      this.isEdit.set(true);
      this.loadCharacter(id);
    } else {
      this.isEdit.set(false);
      this.ownerBrandId = this.route.snapshot.queryParamMap.get('brand') || this.ownerBrandId;
      this.originalSnapshot = this.snapshot();
      this.loading.set(false);
    }
  }

  referenceUrl(filename: string): string {
    return this.useModuleApi()
      ? this.resources.moduleCharacterReferenceUrl(this.formId, filename)
      : this.resources.characterReferenceUrl(this.formId, filename);
  }

  private loadCharacter(id: string): void {
    this.loading.set(true);
    this.error.set(null);
    this.resources.moduleCharacter(id).pipe(
      catchError(() => {
        this.useModuleApi.set(false);
        return this.resources.character(id);
      }),
    ).subscribe({
      next: c => {
        const isMod = 'is_owner' in c || 'collaborations' in c;
        this.useModuleApi.set(isMod);
        this.formId = c.id ?? id;
        this.name = c.name || '';
        this.language = c.language || 'uk';
        this.ownerBrandId = c.owner_brand_id || '';
        this.enabled = c.enabled !== false;
        this.active = c.active;
        this.workflow = c.workflow || '';
        this.systemPrompt = c.system_prompt || '';
        this.voice = { provider: 'none', voice: '', ...(c.voice || {}) };
        this.visual = { style: '', aspect_ratio: '16:9', output_preset: 'youtube', ...(c.visual || {}) };
        const primary = c.visual?.primary_reference;
        this.primaryReference.set(typeof primary === 'string' ? primary : undefined);
        this.generation = { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3, ...(c.generation || {}) };
        this.publishing = { enabled: false, channels: '', ...(c.publishing || {}) };
        if ('references' in c && Array.isArray(c.references)) {
          this.references.set(c.references);
        } else {
          this.loadReferences(this.formId);
        }
        this.originalSnapshot = this.snapshot();
        this.loading.set(false);
      },
      error: err => {
        this.error.set(err?.message || 'Не вдалося завантажити персонажа');
        this.loading.set(false);
      },
    });
  }

  private loadReferences(id: string): void {
    const req = this.useModuleApi()
      ? this.resources.moduleCharacterReferences(id)
      : this.resources.characterReferences(id);
    req.subscribe({
      next: items => this.references.set(items),
      error: () => {},
    });
  }

  addPendingReferences(event: Event): void {
    const input = event.target as HTMLInputElement;
    this.pendingReferences.update(list => [...list, ...Array.from(input.files ?? [])]);
    input.value = '';
  }

  removePendingReference(file: File): void {
    this.pendingReferences.update(list => list.filter(f => f !== file));
  }

  uploadReferences(event: Event): void {
    const input = event.target as HTMLInputElement;
    for (const file of Array.from(input.files ?? [])) {
      const req = this.useModuleApi()
        ? this.resources.moduleUploadCharacterReference(this.formId, file, this.ownerBrandId || undefined)
        : this.resources.uploadCharacterReference(this.formId, file);
      req.subscribe({
        next: () => this.loadReferences(this.formId),
        error: err => this.toast.show(err?.error?.detail || err?.message || 'Не вдалося завантажити зображення', 'error'),
      });
    }
    input.value = '';
  }

  deleteReference(filename: string): void {
    const req = this.useModuleApi()
      ? this.resources.moduleDeleteCharacterReference(this.formId, filename, this.ownerBrandId || undefined)
      : this.resources.deleteCharacterReference(this.formId, filename);
    req.subscribe({
      next: () => {
        if (this.primaryReference() === filename) this.primaryReference.set(undefined);
        this.loadReferences(this.formId);
      },
      error: err => this.toast.show(err?.error?.detail || err?.message || 'Не вдалося видалити зображення', 'error'),
    });
  }

  save(): void {
    if (!this.canSave) return;
    if (!this.formId || !this.name) {
      this.toast.show('ID та назва обов\'язкові', 'error');
      return;
    }
    this.saving.set(true);
    const payload: Character = {
      id: this.formId,
      name: this.name,
      language: this.language,
      enabled: this.enabled,
      owner_brand_id: this.ownerBrandId || undefined,
      workflow: this.workflow || undefined,
      system_prompt: this.systemPrompt,
      voice: this.voice,
      visual: { ...this.visual, primary_reference: this.primaryReference() },
      generation: this.generation,
      publishing: this.publishing,
    };

    const req = this.isEdit()
      ? (this.useModuleApi()
          ? this.resources.moduleUpdateCharacter(this.formId, payload, this.ownerBrandId || undefined)
          : this.resources.updateCharacter(this.formId, payload))
      : this.resources.moduleCreateCharacter(payload, this.ownerBrandId || 'vertep').pipe(
          catchError(() => this.resources.createCharacter(payload)),
        );

    req.subscribe({
      next: () => {
        this.saving.set(false);
        this.originalSnapshot = this.snapshot();
        this.toast.show(this.isEdit() ? 'Персонаж збережено' : 'Персонаж створено', 'success');
        if (!this.isEdit()) {
          // The route component is reused for the new id, so switch to edit mode here.
          const id = this.formId;
          this.uploadPendingReferences().subscribe(() => {
            this.isEdit.set(true);
            this.router.navigate([this.panel + '/characters', id], { replaceUrl: true });
            this.loadCharacter(id);
          });
        }
      },
      error: err => {
        this.saving.set(false);
        this.toast.show(err?.message || 'Помилка збереження', 'error');
      },
    });
  }

  private uploadPendingReferences(): Observable<unknown> {
    const owner = this.ownerBrandId || 'vertep';
    const uploads = this.pendingReferences().map(file =>
      this.resources.moduleUploadCharacterReference(this.formId, file, owner).pipe(catchError(err => {
        this.toast.show(err?.error?.detail || err?.message || 'Не вдалося завантажити зображення', 'error');
        return of(null);
      })));
    this.pendingReferences.set([]);
    return uploads.length ? forkJoin(uploads) : of(null);
  }

  deleteCharacter(): void {
    if (!this.canDelete) return;
    this.confirm.confirm({ title: 'Видалити персонажа', message: `Видалити ${this.formId}?` }).subscribe(ok => {
      if (!ok) return;
      const req = this.useModuleApi()
        ? this.resources.moduleDeleteCharacter(this.formId, this.ownerBrandId || undefined)
        : this.resources.deleteCharacter(this.formId);
      req.subscribe({
        next: () => {
          this.originalSnapshot = this.snapshot();
          this.toast.show('Персонаж видалено', 'success');
          this.router.navigate([this.panel + '/characters']);
        },
        error: err => this.toast.show(err?.message || 'Помилка видалення', 'error'),
      });
    });
  }

  hasUnsavedChanges(): boolean {
    return this.snapshot() !== this.originalSnapshot;
  }

  canDeactivate(): boolean {
    if (this.hasUnsavedChanges()) {
      return confirm('Є незбережені зміни. Закрити без збереження?');
    }
    return true;
  }

  get isActive(): boolean { return this.active !== undefined ? this.active : this.enabled; }

  private snapshot(): string {
    return JSON.stringify({
      id: this.formId,
      name: this.name,
      language: this.language,
      ownerBrandId: this.ownerBrandId,
      enabled: this.enabled,
      workflow: this.workflow,
      systemPrompt: this.systemPrompt,
      voice: this.voice,
      visual: { ...this.visual, primary_reference: this.primaryReference() },
      generation: this.generation,
      publishing: this.publishing,
    });
  }
}
