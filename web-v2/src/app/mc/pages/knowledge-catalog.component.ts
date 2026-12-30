import { ChangeDetectionStrategy, Component, computed, DestroyRef, inject, OnInit, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Subscription } from 'rxjs';
import { KnowledgeSource, ModuleCharacter, ResourcesApiService } from '../../core/api/resources.api';
import { TPipe } from '../../core/i18n/t.pipe';

/** The names the owner gave to the kinds of knowledge (see the upload form in character memory). */
const CATEGORIES = [
  { id: 'licensed', label: 'Канон' }, { id: 'owned', label: 'Власні' }, { id: 'public_domain', label: 'Загальні' },
  { id: 'unverified', label: 'Не підтверджені' }, { id: 'revoked', label: 'Відкликано' },
];

@Component({
  selector: 'app-knowledge-catalog',
  standalone: true,
  imports: [FormsModule, RouterLink, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="space-y-4 rounded-xl border border-border bg-card p-4" data-testid="registered-knowledge">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 class="text-lg font-semibold">{{ 'Зареєстровані джерела знань' | t }}</h2>
          <p class="text-sm text-muted-foreground">{{ 'Файли та зареєстровані джерела — різні сутності. Права та облік джерел визначає модуль Characters.' | t }}</p>
        </div>
        <button type="button" class="rounded-lg border border-border px-3 py-1.5 text-sm" [disabled]="loading()" (click)="reload()">{{ 'Оновити' | t }}</button>
      </header>
      @if (loading()) {
        <p role="status" class="text-sm text-muted-foreground">{{ 'Завантаження...' | t }}</p>
      } @else if (catalogError()) {
        <p role="status" class="text-sm text-destructive">{{ catalogError() | t }}</p>
      } @else {
        <div class="grid min-w-0 items-start gap-4 xl:grid-cols-[minmax(12rem,16rem)_minmax(0,1fr)]">
          <div class="min-w-0 rounded-xl border border-border bg-secondary/30 p-3">
            <h3 class="mb-2 text-sm font-medium">{{ 'Персонажі' | t }}</h3>
            <div class="flex flex-wrap gap-2 xl:flex-col" [attr.aria-label]="'Персонажі' | t">
              @for (character of characters(); track character.id) {
                <button type="button" class="min-w-0 break-words rounded-lg border border-border px-3 py-2 text-left text-sm"
                        [class.bg-accent]="selection()?.id === character.id"
                        [attr.aria-pressed]="selection()?.id === character.id"
                        [attr.data-testid]="'knowledge-character-' + character.id"
                        (click)="select(character)">{{ character.name || character.id }}</button>
              } @empty {
                <p class="text-xs text-muted-foreground">{{ 'Персонажів не знайдено' | t }}</p>
              }
            </div>
          </div>
          <div class="min-w-0 space-y-3">
            @if (selection(); as character) {
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h3 class="break-words text-base font-semibold">{{ character.name || character.id }}</h3>
                <a class="rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground"
                   [routerLink]="['/mc/characters', character.id]" [queryParams]="{tab:'memory'}" data-testid="knowledge-open-memory">{{ 'Відкрити пам’ять персонажа' | t }}</a>
              </div>
              @if (sourcesLoading()) {
                <p role="status" class="text-sm text-muted-foreground">{{ 'Завантаження...' | t }}</p>
              } @else if (sourceError()) {
                <p role="status" class="text-sm text-destructive">{{ sourceError() | t }}</p>
              } @else {
                @if (sources().length) {
                  <div class="flex flex-wrap items-center gap-2">
                    <input type="search" [ngModel]="search()" (ngModelChange)="search.set($event)" [placeholder]="'Пошук джерела' | t" [attr.aria-label]="'Пошук джерела' | t"
                           class="min-w-0 flex-1 rounded-lg border border-border bg-background px-3 py-1.5 text-sm" data-testid="knowledge-search">
                    @for (item of categories(); track item.id) {
                      <button type="button" class="rounded-lg border border-border px-3 py-1.5 text-sm" [class.bg-accent]="category() === item.id" [attr.aria-pressed]="category() === item.id"
                              [attr.data-testid]="'knowledge-category-' + item.id" (click)="category.set(category() === item.id ? '' : item.id)">{{ item.label | t }} ({{ item.count }})</button>
                    }
                  </div>
                }
                <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 2xl:grid-cols-3">
                  @for (source of shown(); track $index) {
                    <article class="min-w-0 space-y-2 rounded-xl border border-border bg-secondary/30 p-4" data-testid="knowledge-registered-source">
                      <h4 class="break-words font-medium">{{ source.title }}</h4>
                      @if (source.source_type) { <span class="text-xs text-muted-foreground">{{ source.source_type }}</span> }
                      <div class="flex flex-wrap items-center gap-2">
                        <span class="rounded-md border border-border bg-card px-2 py-1 text-xs"
                              [class.text-success]="rightsConfirmed(source)"
                              [class.text-destructive]="!rightsConfirmed(source)">{{ rightsLabel(source) | t }}</span>
                        @if (source.linked) { <span class="text-xs text-muted-foreground">{{ 'Спільне джерело' | t }}</span> }
                      </div>
                      @if (source.quarantine_reason && !rightsConfirmed(source)) {
                        <p class="break-words text-xs text-muted-foreground">{{ source.quarantine_reason }}</p>
                      }
                    </article>
                  } @empty {
                    <p class="text-sm text-muted-foreground">{{ (sources().length ? 'Нічого не знайдено' : 'Джерел знань ще немає') | t }}</p>
                  }
                </div>
              }
            } @else {
              <p class="text-sm text-muted-foreground">{{ 'Виберіть персонажа' | t }}</p>
            }
          </div>
        </div>
      }
    </section>
  `,
})
export class KnowledgeCatalogComponent implements OnInit {
  private readonly api = inject(ResourcesApiService);
  private readonly destroyRef = inject(DestroyRef);
  private sourcesRequest: Subscription | null = null;
  readonly characters = signal<ModuleCharacter[]>([]);
  readonly selection = signal<ModuleCharacter | null>(null);
  readonly sources = signal<KnowledgeSource[]>([]);
  readonly search = signal('');
  readonly category = signal('');
  readonly categories = computed(() => CATEGORIES
    .map(item => ({ ...item, count: this.sources().filter(source => this.categoryOf(source) === item.id).length }))
    .filter(item => item.count));
  readonly shown = computed(() => {
    const term = this.search().trim().toLocaleLowerCase();
    return this.sources().filter(source => (!this.category() || this.categoryOf(source) === this.category())
      && (!term || source.title.toLocaleLowerCase().includes(term)));
  });
  readonly loading = signal(false);
  readonly sourcesLoading = signal(false);
  readonly catalogError = signal('');
  readonly sourceError = signal('');

  ngOnInit(): void { this.reload(); }

  reload(): void {
    this.sourcesRequest?.unsubscribe();
    this.sourcesRequest = null;
    this.selection.set(null);
    this.characters.set([]);
    this.sources.set([]);
    this.sourcesLoading.set(false);
    this.sourceError.set('');
    this.catalogError.set('');
    this.loading.set(true);
    this.api.moduleCharacters().pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: items => {
        if (Array.isArray(items)) this.characters.set(items);
        else this.catalogError.set('Не вдалося отримати список персонажів');
        this.loading.set(false);
      },
      error: () => { this.catalogError.set('Не вдалося отримати список персонажів'); this.loading.set(false); },
    });
  }

  select(character: ModuleCharacter): void {
    // Character list and source list share the existing server-enforced visibility/brand rules.
    this.sourcesRequest?.unsubscribe();
    this.selection.set(character);
    this.search.set('');
    this.category.set('');
    this.sources.set([]);
    this.sourceError.set('');
    this.sourcesLoading.set(true);
    this.sourcesRequest = this.api.moduleCharacterKnowledgeSources(character.id, character.owner_brand_id)
      .pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
        next: items => {
          if (Array.isArray(items)) this.sources.set(items);
          else this.sourceError.set('Джерела знань цього персонажа недоступні');
          this.sourcesLoading.set(false);
        },
        error: () => { this.sourceError.set('Джерела знань цього персонажа недоступні'); this.sourcesLoading.set(false); },
      });
  }
  rightsConfirmed(source: KnowledgeSource): boolean {
    return ['owned', 'licensed', 'public_domain'].includes(source.rights_status);
  }
  private categoryOf(source: KnowledgeSource): string {
    return CATEGORIES.some(item => item.id === source.rights_status) ? source.rights_status : 'unverified';
  }
  rightsLabel(source: KnowledgeSource): string {
    if (this.rightsConfirmed(source)) return 'Права підтверджено';
    return source.rights_status === 'revoked' ? 'Відкликано' : 'У карантині';
  }
}
