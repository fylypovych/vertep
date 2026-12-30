import { ChangeDetectionStrategy, Component, Input, OnChanges, OnDestroy, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { concatMap, finalize, from, Observable } from 'rxjs';
import { TPipe } from '../core/i18n/t.pipe';
import { VertepDatePipe } from './vertep-date.pipe';
import { AcquiredMemory, KnowledgeItem, KnowledgeSource, ModuleCharacter, PdfConversion, ResourcesApiService } from '../core/api/resources.api';
import { SettingsApiService } from '../core/api/settings.api';
import { I18nService } from '../core/i18n/i18n.service';
import { ConfirmService } from '../core/services/confirm.service';
import { PolicyService } from '../core/services/policy.service';

const SOURCE_TYPES: Record<string, string> = { txt: 'text', md: 'markdown', docx: 'docx', html: 'html' };
const POLL_MS = 3000;
const VERIFIED = ['owned', 'licensed', 'public_domain'];
const CONTENT_LIMIT = 200;
/** Rejected and removed records are not waiting for approval. */
const CLOSED = ['blocked', 'revoked', 'deleted'];
const DAY_MS = 86_400_000;
type Part = 'knowledge' | 'canon' | 'acquired';

/** Character memory: knowledge (reference books), canon (life facts), acquired from chats (owner decision 18.12.2026). */
@Component({
  selector: 'app-character-memory',
  standalone: true,
  imports: [FormsModule, TPipe, VertepDatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="space-y-4" data-testid="character-memory">
      <h3 class="text-lg font-semibold text-foreground">{{ 'Пам\\'ять' | t }}</h3>
      @if (unavailable()) {
        <p class="text-sm text-muted-foreground" data-testid="memory-unavailable">{{ 'Пам\\'ять недоступна: модуль Characters не працює' | t }}</p>
      } @else {
        @if (message()) { <p class="text-sm text-destructive" role="status" data-testid="memory-message">{{ message() | t }}</p> }

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div class="rounded-xl border border-border bg-card p-4"><p class="text-xs text-muted-foreground">{{ 'Знання' | t }}</p><strong class="mt-1 block text-2xl font-semibold">{{ sources().length }}</strong></div>
          <div class="rounded-xl border border-border bg-card p-4"><p class="text-xs text-muted-foreground">{{ 'Канон' | t }}</p><strong class="mt-1 block text-2xl font-semibold">{{ canon().length }}</strong></div>
          <div class="rounded-xl border border-border bg-card p-4"><p class="text-xs text-muted-foreground">{{ 'Набута з розмов' | t }}</p><strong class="mt-1 block text-2xl font-semibold">{{ acquired().length }}</strong></div>
        </div>
        <div class="flex flex-wrap items-end gap-2" data-testid="memory-filters">
          <input type="search" [ngModel]="search()" (ngModelChange)="search.set($event)" [placeholder]="'Пошук у пам’яті' | t" [attr.aria-label]="'Пошук у пам’яті' | t" class="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 text-sm" data-testid="memory-search">
          <select [ngModel]="part()" (ngModelChange)="part.set($event)" [attr.aria-label]="'Частина пам’яті' | t" class="rounded-md border border-border bg-background px-2 py-1 text-sm" data-testid="memory-part">
            <option value="">{{ 'Уся пам’ять' | t }}</option>
            @for (item of parts; track item.id) { <option [value]="item.id">{{ item.label | t }}</option> }
          </select>
          <select [ngModel]="days()" (ngModelChange)="days.set(+$event)" [attr.aria-label]="'Період' | t" class="rounded-md border border-border bg-background px-2 py-1 text-sm" data-testid="memory-period">
            <option [value]="0">{{ 'Увесь час' | t }}</option>
            <option [value]="7">{{ 'Останні 7 днів' | t }}</option>
            <option [value]="30">{{ 'Останні 30 днів' | t }}</option>
          </select>
        </div>
        <div class="grid min-w-0 gap-4 xl:grid-cols-2">
        <div class="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 xl:col-span-2" data-testid="memory-knowledge" [hidden]="!shows('knowledge')">
          <h4 class="text-sm font-medium">{{ 'Знання' | t }}</h4>
          <p class="text-xs text-muted-foreground">{{ 'Книги й документи, якими персонаж користується як довідкою. Це не факти.' | t }}</p>
          @for (c of conversions(); track c.task_id) {
            <div class="break-words rounded-lg border border-border bg-secondary/30 p-3 text-sm" role="status" data-testid="memory-conversion">
              <div class="font-medium">{{ c.title }} <span class="text-xs text-muted-foreground">PDF</span></div>
              @if (c.status === 'failed') { <div class="text-xs text-destructive">{{ c.error | t }}</div> }
              @else if (c.status === 'queued') { <div class="text-xs text-muted-foreground">{{ 'У черзі: обробка почнеться, щойно звільниться обробник' | t }}</div> }
              @else { <div class="text-xs text-muted-foreground">{{ 'Обробляється: текст з PDF з’явиться тут, сам PDF буде видалено' | t }}</div> }
            </div>
          }
          @for (s of shownSources(); track $index) {
            <div class="break-words rounded-lg border border-border bg-secondary/30 p-3 text-sm" data-testid="memory-source">
              <div class="font-medium">{{ s.title }} <span class="text-xs text-muted-foreground">{{ s.source_type }}</span></div>
              @if (verified(s)) {
                <div class="text-xs text-muted-foreground">{{ 'Права підтверджено' | t }} · {{ ((s.page_count ?? 0) > 0 ? 'розібрано' : 'розбирається…') | t }}</div>
              } @else if (s.rights_status === 'revoked') {
                <div class="text-xs text-muted-foreground">{{ 'Відкликано' | t }}</div>
              } @else {
                <div class="text-xs text-destructive">{{ 'У карантині' | t }}@if (s.quarantine_reason) { : {{ s.quarantine_reason }} }</div>
              }
              @if (canManageSources() && s.source_id && s.rights_status !== 'revoked') {
                <div class="mt-2 flex flex-wrap items-center gap-2">
                  @if (s.linked) {
                    <span class="text-xs text-muted-foreground">{{ 'Спільне джерело' | t }}</span>
                    <button type="button" class="rounded-md border border-border px-2 py-1 text-xs" [disabled]="linkBusy()" (click)="removeSource(s)" data-testid="memory-detach">{{ 'Від’єднати' | t }}</button>
                  } @else {
                    <button type="button" class="rounded-md border border-border px-2 py-1 text-xs text-destructive" [disabled]="linkBusy()" (click)="removeSource(s)" data-testid="memory-delete-source">{{ 'Видалити' | t }}</button>
                  }
                </div>
              }
            </div>
          } @empty {
            <p class="text-sm text-muted-foreground">{{ (sources().length ? 'Нічого не знайдено' : 'Джерел знань ще немає') | t }}</p>
          }
          <div class="flex flex-wrap items-end gap-2">
            <input type="text" [(ngModel)]="title" [placeholder]="'Назва' | t" class="rounded-md border border-border bg-background px-2 py-1 text-sm" data-testid="memory-upload-title">
            <label class="flex flex-col gap-1 text-xs text-muted-foreground">
              {{ 'Тип знань' | t }}
              <select [(ngModel)]="rights" class="rounded-md border border-border bg-background px-2 py-1 text-sm text-foreground" aria-describedby="memory-rights-hint" data-testid="memory-upload-rights">
                @for (item of rightsOptions; track item.id) { <option [value]="item.id">{{ item.label | t }}</option> }
              </select>
            </label>
            <label class="cursor-pointer rounded-md border border-border px-3 py-1 text-sm focus-within:outline-2" [class.opacity-50]="uploading()">
              {{ 'Вибрати файл' | t }}
              <input type="file" accept=".txt,.md,.pdf,.docx,.html" class="sr-only" [disabled]="uploading()"
                     (change)="choose($event)" data-testid="memory-upload-file">
            </label>
            <button type="button" class="rounded-md bg-primary px-3 py-1 text-sm font-medium text-primary-foreground disabled:opacity-50" [disabled]="!chosen() || uploading()"
                    (click)="upload()" data-testid="memory-upload-submit">{{ (uploading() ? 'Завантаження...' : 'Завантажити файл') | t }}</button>
          </div>
          <p class="break-all text-sm" role="status" data-testid="memory-upload-chosen">
            @if (chosen(); as file) { {{ 'Вибрано' | t }}: {{ file.name }} ({{ fileSize(file.size) }}) }
          </p>
          <p id="memory-rights-hint" class="text-xs text-muted-foreground" data-testid="memory-rights-hint">
            @for (item of rightsOptions; track item.id) { @if (item.id === rights) { {{ item.hint | t }} } }
          </p>
          <p class="text-xs text-muted-foreground">{{ 'З PDF зберігається лише текст, сам файл після обробки видаляється.' | t }}</p>
          @if (canManageSources()) {
          <button type="button" class="rounded-md border border-border px-3 py-1 text-sm" [disabled]="linkBusy()" (click)="showLinkPicker()" data-testid="memory-link-picker">{{ 'Підключити наявну книгу' | t }}</button>
          @if (linkPicker()) {
            <div class="flex flex-wrap items-end gap-2 rounded-md border border-border p-2" data-testid="memory-link-form">
              <label class="flex flex-col gap-1 text-xs text-muted-foreground">
                {{ 'Персонаж-джерело' | t }}
                <select [ngModel]="fromCharacter()" (ngModelChange)="selectLinkCharacter($event)" [disabled]="linkBusy()" class="rounded-md border border-border bg-background px-2 py-1 text-sm text-foreground" data-testid="memory-link-character">
                  <option value="">{{ 'Виберіть персонажа' | t }}</option>
                  @for (c of linkCharacters(); track c.id) { <option [value]="c.id">{{ c.name || c.id }}</option> }
                </select>
              </label>
              <label class="flex flex-col gap-1 text-xs text-muted-foreground">
                {{ 'Джерело знань' | t }}
                <select [ngModel]="fromSource()" (ngModelChange)="fromSource.set($event)" [disabled]="linkBusy() || !fromCharacter()" class="rounded-md border border-border bg-background px-2 py-1 text-sm text-foreground" data-testid="memory-link-source">
                  <option value="">{{ 'Виберіть джерело' | t }}</option>
                  @for (source of linkSources(); track source.source_id) { <option [value]="source.source_id">{{ source.title }}</option> }
                </select>
              </label>
              <button type="button" class="rounded-md bg-primary px-2 py-1 text-sm text-primary-foreground disabled:opacity-50" [disabled]="linkBusy() || !fromCharacter() || !fromSource()" (click)="attachSource()" data-testid="memory-link-submit">{{ 'Підключити' | t }}</button>
              <button type="button" class="rounded-md border border-border px-2 py-1 text-sm" [disabled]="linkBusy()" (click)="linkPicker.set(false)">{{ 'Скасувати' | t }}</button>
            </div>
          }
          }
        </div>

        <div class="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4" data-testid="memory-canon" [hidden]="!shows('canon')">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h4 class="text-sm font-medium">{{ 'Канон' | t }}</h4>
            @if (drafts().length > 1) {
              <button type="button" class="rounded-md bg-primary px-2 py-1 text-xs text-primary-foreground disabled:opacity-50" [disabled]="approving()" (click)="approveAll()" data-testid="memory-approve-all">{{ 'Погодити всі' | t }} ({{ drafts().length }})</button>
            }
          </div>
          @for (i of shownCanon(); track i.item_id) {
            <div class="break-words rounded-lg border border-border bg-secondary/30 p-3 text-sm" data-testid="memory-canon-item">
              <div class="font-medium">{{ i.title }}</div>
              <div class="text-muted-foreground">{{ short(i.content) }}</div>
              <div class="text-xs text-muted-foreground">
                {{ (i.status === 'approved' ? 'у каноні' : 'на погодженні') | t }}@if (i.provenance?.job_id) { · {{ 'з ролика' | t }} }
              </div>
              @if (i.status !== 'approved') {
                <div class="mt-2 flex flex-wrap gap-2">
                  <button type="button" class="rounded-md bg-primary px-2 py-1 text-xs text-primary-foreground" (click)="act(api.moduleCharacterKnowledgeApprove(characterId, i.item_id, brandId))" data-testid="memory-approve">{{ 'Погодити' | t }}</button>
                  <button type="button" class="rounded-md border border-border px-2 py-1 text-xs" (click)="act(api.moduleCharacterKnowledgeReject(characterId, i.item_id, brandId))" data-testid="memory-reject">{{ 'Відхилити' | t }}</button>
                </div>
              }
            </div>
          } @empty {
            <p class="text-sm text-muted-foreground">{{ (canon().length ? 'Нічого не знайдено' : 'Фактів у каноні ще немає') | t }}</p>
          }
        </div>

        <div class="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4" data-testid="memory-acquired" [hidden]="!shows('acquired')">
          <h4 class="text-sm font-medium">{{ 'Набута з розмов' | t }}</h4>
          @for (m of shownAcquired(); track m.item_id) {
            <div class="break-words rounded-lg border border-border bg-secondary/30 p-3 text-sm" data-testid="memory-acquired-item">
              <div class="text-xs text-muted-foreground">{{ m.occurred_at | vertepDate }}</div>
              <div>{{ m.body }}</div>
              <div class="mt-2 flex flex-wrap gap-2">
                <button type="button" class="rounded-md border border-border px-2 py-1 text-xs" (click)="forget(m)" data-testid="memory-forget">{{ 'Забути' | t }}</button>
                <button type="button" class="rounded-md bg-primary px-2 py-1 text-xs text-primary-foreground" (click)="act(api.moduleCharacterAcquiredToCanon(characterId, m.item_id, brandId))" data-testid="memory-to-canon">{{ 'Перенести в канон' | t }}</button>
              </div>
            </div>
          } @empty {
            <p class="text-sm text-muted-foreground">{{ (acquired().length ? 'Нічого не знайдено' : 'Набутої пам\\'яті ще немає') | t }}</p>
          }
        </div>

        <div class="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 xl:col-span-2" data-testid="memory-timeline">
          <h4 class="text-sm font-medium">{{ 'Хронологія' | t }}</h4>
          <ol class="max-h-96 space-y-2 overflow-y-auto border-l border-border pl-3">
            @for (e of timeline(); track e.key) {
              <li class="break-words text-sm" data-testid="memory-timeline-entry">
                <span class="text-xs text-muted-foreground">{{ e.at | vertepDate }} · {{ e.label | t }}</span>
                <div>{{ e.text }}</div>
              </li>
            } @empty {
              <li class="text-sm text-muted-foreground">{{ 'Записів із датою немає' | t }}</li>
            }
          </ol>
        </div>
        </div>
      }
    </section>
  `,
})
export class CharacterMemoryComponent implements OnChanges, OnDestroy {
  @Input({ required: true }) characterId!: string;
  @Input() brandId = '';
  readonly api = inject(ResourcesApiService);
  private confirm = inject(ConfirmService);
  private policy = inject(PolicyService);
  private i18n = inject(I18nService);
  private readonly limitMb = signal(25);
  private readonly pdfLimitMb = signal(100);
  readonly conversions = signal<PdfConversion[]>([]);
  private pollTimer?: ReturnType<typeof setTimeout>;
  readonly sources = signal<KnowledgeSource[]>([]);
  readonly canon = signal<KnowledgeItem[]>([]);
  readonly acquired = signal<AcquiredMemory[]>([]);
  readonly unavailable = signal(false);
  readonly message = signal('');
  readonly uploading = signal(false);
  readonly chosen = signal<File | null>(null);
  readonly approving = signal(false);
  readonly drafts = computed(() => this.canon().filter(i => i.status === 'draft'));
  readonly search = signal('');
  readonly part = signal<Part | ''>('');
  readonly days = signal(0);
  readonly parts: { id: Part; label: string }[] = [
    { id: 'knowledge', label: 'Знання' }, { id: 'canon', label: 'Канон' }, { id: 'acquired', label: 'Набута з розмов' },
  ];
  readonly shownSources = computed(() => this.sources().filter(s => this.matches(s.created_at, s.title)));
  readonly shownCanon = computed(() => this.canon().filter(i => this.matches(i.created_at, i.title, i.content)));
  readonly shownAcquired = computed(() => this.acquired().filter(m => this.matches(m.occurred_at, m.body)));
  /** Every dated record that passes the filters, newest first. */
  readonly timeline = computed(() => [
    ...(this.shows('knowledge') ? this.shownSources().map((s, n) => ({ key: 's' + (s.source_id ?? n), at: s.created_at, label: 'Знання', text: s.title })) : []),
    ...(this.shows('canon') ? this.shownCanon().map(i => ({ key: 'c' + i.item_id, at: i.created_at, label: 'Канон', text: i.title || this.short(i.content) })) : []),
    ...(this.shows('acquired') ? this.shownAcquired().map(m => ({ key: 'a' + m.item_id, at: m.occurred_at, label: 'Набута з розмов', text: this.short(m.body) })) : []),
  ].filter(e => !!e.at).sort((a, b) => Date.parse(b.at!) - Date.parse(a.at!)));
  readonly linkPicker = signal(false);
  readonly linkBusy = signal(false);
  readonly linkCharacters = signal<ModuleCharacter[]>([]);
  readonly linkSources = signal<KnowledgeSource[]>([]);
  readonly fromCharacter = signal('');
  readonly fromSource = signal('');
  private pickerGeneration = 0;
  title = '';
  rights = 'owned';

  constructor() {
    inject(SettingsApiService).requestLimitSettings().subscribe({
      next: value => { this.limitMb.set(value.max_knowledge_mb ?? 25); this.pdfLimitMb.set(value.max_file_mb ?? 100); },
      error: () => undefined, // the server still checks the size
    });
  }

  ngOnChanges(): void { this.pickerGeneration++; this.linkPicker.set(false); this.linkBusy.set(false); this.conversions.set([]); this.chosen.set(null); this.search.set(''); this.part.set(''); this.days.set(0); this.load(); }
  ngOnDestroy(): void { clearTimeout(this.pollTimer); this.pollTimer = undefined; this.destroyed = true; }
  private destroyed = false;
  readonly rightsOptions = [
    { id: 'licensed', label: 'Канон',
      hint: 'Офіційний матеріал, на який ви маєте дозвіл або ліцензію. Після обробки його фрагменти з’являться в розділі «Канон» і діятимуть після погодження.' },
    { id: 'owned', label: 'Власні',
      hint: 'Матеріал створили ви або ваша команда. Персонаж користуватиметься ним після обробки.' },
    { id: 'public_domain', label: 'Загальні',
      hint: 'Матеріал вільний для всіх, наприклад стара класика або народні тексти. Персонаж користуватиметься ним після обробки.' },
    { id: 'unverified', label: 'Не підтверджені',
      hint: 'Файл збережеться в карантині. Персонаж не користуватиметься ним, доки права не підтверджено.' },
  ];
  verified = (s: KnowledgeSource): boolean => VERIFIED.includes(s.rights_status);
  short = (t?: string): string => (t ?? '').length > CONTENT_LIMIT ? (t ?? '').slice(0, CONTENT_LIMIT) + '…' : (t ?? '');

  shows = (part: Part): boolean => !this.part() || this.part() === part;
  private matches(at: string | undefined, ...texts: (string | undefined)[]): boolean {
    const term = this.search().trim().toLocaleLowerCase();
    // A record without a date stays out of any period but «all time».
    return (!this.days() || (!!at && Date.now() - Date.parse(at) <= this.days() * DAY_MS))
      && (!term || texts.some(text => text?.toLocaleLowerCase().includes(term)));
  }

  load(): void {
    this.unavailable.set(false);
    this.guard(this.api.moduleCharacterKnowledgeSources(this.characterId, this.brandId), v => this.sources.set(v ?? []));
    this.guard(this.api.moduleCharacterCanon(this.characterId, this.brandId), v => this.canon.set((v ?? []).filter(i => !CLOSED.includes(i.status))));
    this.guard(this.api.moduleCharacterAcquired(this.characterId, this.brandId), v => this.acquired.set(v ?? []));
    this.pollConversions();
  }

  /** While a PDF is being read, look again; when one is done, show its new source. */
  private pollConversions(): void {
    clearTimeout(this.pollTimer);
    const target = this.characterId;
    const again = () => { if (!this.destroyed) this.pollTimer = setTimeout(() => this.pollConversions(), POLL_MS); };
    this.api.characterPdfConversions(target, this.brandId).subscribe({
      next: value => {
        if (this.destroyed || target !== this.characterId) return;
        const items = value ?? [];
        const done = this.conversions().some(old => old.status !== 'failed' && !items.some(i => i.task_id === old.task_id));
        this.conversions.set(items);
        if (done) this.load();
        else if (items.some(i => i.status !== 'failed')) again();
      },
      error: () => { if (target === this.characterId && this.conversions().some(i => i.status !== 'failed')) again(); },
    });
  }

  private guard<T>(req: Observable<T>, ok: (v: T) => void): void {
    req.subscribe({ next: ok, error: (e: { status?: number }) => this.fail(e) });
  }

  private sizeMessage(limit: number): string {
    const t = (text: string) => this.i18n.t(text);
    return `${t('Файл порожній або більший за')} ${limit} ${t('МБ')}. ${t('Зменште його чи розділіть на частини.')}`;
  }

  private fail(e: { status?: number }): void {
    if (e.status === 404 || e.status === 503) this.unavailable.set(true);
    else this.message.set(e.status === 413 ? this.sizeMessage(this.limitMb()) : 'Не вдалося виконати дію з пам\'яттю');
  }

  act(req: Observable<unknown>): void {
    this.message.set('');
    req.subscribe({ next: () => this.load(), error: (e: { status?: number }) => this.fail(e) });
  }

  canManageSources(): boolean { return this.policy.userRole() === 'admin' || (this.policy.userBrands() ?? []).includes(this.brandId); }

  showLinkPicker(): void {
    if (!this.canManageSources()) return;
    this.linkPicker.set(true);
    this.linkBusy.set(true);
    this.message.set('');
    this.linkCharacters.set([]);
    this.linkSources.set([]);
    this.fromCharacter.set('');
    this.fromSource.set('');
    const generation = ++this.pickerGeneration;
    this.api.moduleCharacters().subscribe({
      next: items => {
        if (generation !== this.pickerGeneration) return;
        this.linkCharacters.set((items || []).filter(c => c.id !== this.characterId));
        this.linkBusy.set(false);
      },
      error: () => { if (generation === this.pickerGeneration) { this.linkBusy.set(false); this.message.set("Не вдалося отримати список персонажів"); } },
    });
  }

  selectLinkCharacter(id: string): void {
    this.fromCharacter.set(id);
    this.fromSource.set('');
    this.linkSources.set([]);
    this.message.set('');
    const generation = ++this.pickerGeneration;
    if (!id) { this.linkBusy.set(false); return; }
    this.linkBusy.set(true);
    this.api.moduleCharacterKnowledgeSources(id, this.brandId).subscribe({
      next: items => {
        if (generation !== this.pickerGeneration) return;
        this.linkSources.set((items || []).filter(s => s.source_id && s.file_path && !s.linked && s.file_path.startsWith('knowledge/' + id + '/') && this.verified(s)));
        this.linkBusy.set(false);
      },
      error: () => { if (generation === this.pickerGeneration) { this.linkBusy.set(false); this.message.set('Джерела знань цього персонажа недоступні'); } },
    });
  }

  attachSource(): void {
    if (!this.canManageSources() || this.linkBusy() || !this.fromCharacter() || !this.fromSource()) return;
    this.sourceAction(this.api.moduleCharacterKnowledgeAttach(this.characterId, this.fromCharacter(), this.fromSource(), this.brandId));
  }

  removeSource(source: KnowledgeSource): void {
    const sourceId = source.source_id;
    if (!this.canManageSources() || !sourceId || this.linkBusy()) return;
    const generation = this.pickerGeneration;
    const target = this.characterId;
    const brand = this.brandId;
    const action = source.linked ? 'Від’єднати' : 'Видалити';
    this.confirm.confirm({
      title: action, message: source.linked ? 'Від’єднати спільне джерело, зберігши оригінальний файл?' : 'Файл, його фрагменти й створені з нього записи канону буде видалено назавжди.',
      confirmText: action,
    }).subscribe(ok => {
      if (!ok || !this.canManageSources() || this.linkBusy() || generation !== this.pickerGeneration || target !== this.characterId) return;
      this.sourceAction(source.linked
        ? this.api.moduleCharacterKnowledgeDetach(target, sourceId, brand)
        : this.api.moduleCharacterKnowledgeDelete(target, sourceId, brand));
    });
  }

  private sourceAction(req: Observable<unknown>): void {
    this.message.set('');
    this.linkBusy.set(true);
    const generation = ++this.pickerGeneration;
    req.subscribe({
      next: () => {
        if (generation !== this.pickerGeneration) return;
        this.linkBusy.set(false);
        this.linkPicker.set(false);
        this.load();
      },
      error: (e: { status?: number; message?: string }) => {
        if (generation !== this.pickerGeneration) return;
        this.linkBusy.set(false);
        if (e.status === 409 && e.message?.includes('Knowledge file is linked')) {
          this.message.set('Файл використовується іншим персонажем. Спочатку від’єднайте спільне джерело.');
        } else {
          this.message.set(e.message || "Не вдалося виконати дію з пам’яттю");
        }
      },
    });
  }

  approveAll(): void {
    const ids = this.drafts().map(i => i.item_id);
    const target = this.characterId;
    const brand = this.brandId;
    this.confirm.confirm({ title: 'Погодити всі', message: 'Погодити всі записи, що чекають у каноні?', confirmText: 'Погодити всі' }).subscribe(ok => {
      if (!ok || this.approving()) return;
      this.approving.set(true);
      this.message.set('');
      from(ids).pipe(
        concatMap(id => this.api.moduleCharacterKnowledgeApprove(target, id, brand)),
        finalize(() => { this.approving.set(false); this.load(); }),
      ).subscribe({ error: (e: { status?: number }) => this.fail(e) });
    });
  }

  forget(m: AcquiredMemory): void {
    this.confirm.confirm({ title: 'Забути', message: 'Забути цей запис?', confirmText: 'Забути' }).subscribe(ok => {
      if (ok) this.act(this.api.moduleCharacterAcquiredForget(this.characterId, m.item_id, this.brandId));
    });
  }

  private extension(file: File): string { return file.name.split('.').pop()?.toLowerCase() ?? ''; }
  fileSize(bytes: number): string { return `${(bytes / 1024 / 1024).toFixed(1)} ${this.i18n.t('МБ')}`; }

  /** Only checks and shows the file; nothing is sent until «Завантажити файл». */
  choose(ev: Event): void {
    const input = ev.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    this.chosen.set(null);
    const ext = this.extension(file);
    const limit = ext === 'pdf' ? this.pdfLimitMb() : this.limitMb();
    if (ext !== 'pdf' && !SOURCE_TYPES[ext]) this.message.set('Непідтримуваний тип файлу');
    else if (!file.size || file.size > limit * 1024 * 1024) this.message.set(this.sizeMessage(limit));
    else { this.message.set(''); this.chosen.set(file); }
  }

  private uploaded(): void { this.uploading.set(false); this.title = ''; this.chosen.set(null); this.load(); }

  upload(): void {
    const file = this.chosen();
    if (!file || this.uploading()) return;
    const ext = this.extension(file);
    if (ext === 'pdf') { this.uploadPdf(file); return; }
    const reader = new FileReader();
    reader.onload = () => {
      this.uploading.set(true);
      this.message.set('');
      const body = {
        title: this.title.trim() || file.name, filename: file.name, source_type: SOURCE_TYPES[ext],
        data_base64: String(reader.result).split(',')[1] ?? '', rights_status: this.rights,
        ...(this.rights === 'licensed' ? { canon: true } : {}),
      };
      this.api.characterKnowledgeUpload(this.characterId, body, this.brandId).subscribe({
        next: answer => {
          this.uploaded();
          if (answer?.extraction === 'not_queued') this.message.set('Черга книг заповнена. Завантажте цей файл ще раз пізніше');
        },
        error: (e: { status?: number }) => { this.uploading.set(false); this.fail(e); },
      });
    };
    reader.readAsDataURL(file);
  }

  private uploadPdf(file: File): void {
    const form = new FormData();
    form.append('title', (this.title.trim() || file.name.replace(/\.pdf$/i, '')).slice(0, 200));
    form.append('rights_status', this.rights);
    form.append('canon', String(this.rights === 'licensed'));
    form.append('file', file);
    this.uploading.set(true);
    this.message.set('');
    this.api.characterPdfUpload(this.characterId, form, this.brandId).subscribe({
      next: () => this.uploaded(),
      error: (e: { status?: number; message?: string }) => {
        this.uploading.set(false);
        this.message.set(e.status === 413 ? this.sizeMessage(this.pdfLimitMb()) : e.message || 'Не вдалося виконати дію з пам\'яттю');
      },
    });
  }
}
