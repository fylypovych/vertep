import { ChangeDetectionStrategy, Component, Input, OnChanges, inject, signal } from '@angular/core';
import { DatePipe } from '@angular/common';
import { CharacterRevision, CharacterUsage, ResourcesApiService } from '../core/api/resources.api';
import { TPipe } from '../core/i18n/t.pipe';

@Component({
  selector: 'app-character-history',
  standalone: true,
  imports: [DatePipe, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="space-y-4" data-testid="character-history">
      <h3 class="text-sm font-semibold text-foreground">{{ 'Використання персонажа' | t }}</h3>
      @if (usage(); as summary) {
        <dl class="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2" data-testid="character-usage">
          <div class="rounded-xl border border-border bg-card p-4"><dt class="text-xs text-muted-foreground">{{ 'Завдання' | t }}</dt><dd class="mt-1 text-2xl font-semibold" data-testid="character-usage-jobs">{{ summary.total_jobs }}</dd></div>
          <div class="rounded-xl border border-border bg-card p-4"><dt class="text-xs text-muted-foreground">{{ 'Бренди' | t }}</dt><dd class="mt-1 text-2xl font-semibold" data-testid="character-usage-brands">{{ summary.total_brands }}</dd></div>
        </dl>
      } @else if (usageError()) {
        <p role="status" class="text-sm text-destructive">{{ 'Не вдалося завантажити використання персонажа' | t }}</p>
      } @else {
        <p class="text-sm text-muted-foreground">{{ 'Завантаження...' | t }}</p>
      }
      <div class="space-y-3 rounded-xl border border-border bg-card p-4">
      <h3 class="text-sm font-semibold text-foreground">{{ 'Історія версій' | t }}</h3>
      @if (versions(); as items) {
        @for (item of items; track item.revision_id) {
          <div class="relative rounded-r-lg border-l-2 border-primary bg-secondary/30 p-3 text-sm break-words" data-testid="character-revision">
            <div class="font-medium">{{ 'Версія' | t }} {{ item.version }} · {{ actionLabel(item.action) | t }}</div>
            <div class="text-xs text-muted-foreground">{{ item.at | date:'medium' }} · {{ item.actor_brand_id }}</div>
            @if (item.changed_fields.length) {
              <div class="text-xs text-muted-foreground">{{ 'Змінені поля' | t }}: {{ item.changed_fields.join(', ') }}</div>
            }
          </div>
        } @empty {
          <p class="text-sm text-muted-foreground">{{ 'Історія версій ще порожня' | t }}</p>
        }
      } @else if (versionsError()) {
        <p role="status" class="text-sm text-destructive">{{ 'Не вдалося завантажити історію версій' | t }}</p>
      } @else {
        <p class="text-sm text-muted-foreground">{{ 'Завантаження...' | t }}</p>
      }
      </div>
    </section>
  `,
})
export class CharacterHistoryComponent implements OnChanges {
  @Input({ required: true }) characterId!: string;
  private readonly api = inject(ResourcesApiService);
  readonly versions = signal<CharacterRevision[] | null>(null);
  readonly usage = signal<CharacterUsage | null>(null);
  readonly versionsError = signal(false);
  readonly usageError = signal(false);

  ngOnChanges(): void {
    const id = this.characterId;
    this.versions.set(null);
    this.usage.set(null);
    this.versionsError.set(false);
    this.usageError.set(false);
    this.api.moduleCharacterVersions(id).subscribe({
      next: rows => { if (this.characterId === id) this.versions.set(rows); },
      error: () => { if (this.characterId === id) this.versionsError.set(true); },
    });
    this.api.moduleCharacterUsage(id).subscribe({
      next: data => { if (this.characterId === id) this.usage.set(data); },
      error: () => { if (this.characterId === id) this.usageError.set(true); },
    });
  }

  actionLabel(action: string): string {
    return ({
      create: 'Створення', migrate: 'Імпорт', update: 'Редагування',
      activate: 'Активація', deactivate: 'Деактивація',
      reference_upload: 'Додавання референсу', reference_delete: 'Видалення референсу',
    } as Record<string, string>)[action] || action;
  }
}
