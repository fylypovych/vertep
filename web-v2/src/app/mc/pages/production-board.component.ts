import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { DatePipe, NgTemplateOutlet } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { BehaviorSubject, EMPTY, catchError, exhaustMap, of, switchMap, timer } from 'rxjs';
import { statusLabel } from '../../core/presentation';

const LANES = {
  planned: 'Заплановано / наступний етап',
  active: 'У роботі',
  decision: 'Потребує рішення / на паузі',
  terminal: 'Завершено / скасовано',
  failed: 'Помилка',
} as const;

type LaneId = keyof typeof LANES;
type Card = { job_id: string; topic: string; brand_id: string; status: string;
  updated_at: string; worker: { node_name: string } | null };
type CardPage = { cards: Card[]; total: number };
type Lane = CardPage & { id: LaneId };
type Board = { lanes: Lane[]; unknown: CardPage; brand_ids: string[]; statuses: string[];
  observed_at: string; offset: number; limit: number };
type Query = { brand_id: string; status: string; q: string; offset: number };

@Component({
  selector: 'app-production-board',
  imports: [DatePipe, NgTemplateOutlet, RouterLink],
  templateUrl: './production-board.component.html',
  styleUrl: './production-board.component.css',
})
export class ProductionBoardComponent {
  private readonly http = inject(HttpClient);
  private readonly destroyRef = inject(DestroyRef);
  private readonly query = new BehaviorSubject<Query>({ brand_id: '', status: '', q: '', offset: 0 });
  private readonly pageSize = 20;
  private searchTimer?: ReturnType<typeof setTimeout>;
  protected readonly searchText = signal('');
  protected readonly board = signal<Board | null>(null);
  protected readonly filters = signal<{ brand_ids: string[]; statuses: string[] }>({ brand_ids: [], statuses: [] });
  protected readonly failed = signal(false);
  protected readonly mobileLane = signal<LaneId>('planned');
  protected readonly lanes = LANES;
  protected readonly maxTotal = computed(() => {
    const data = this.board();
    return data ? Math.max(data.unknown.total, ...data.lanes.map(lane => lane.total)) : 0;
  });

  constructor() {
    this.query.pipe(
      switchMap(query => timer(0, 8000).pipe(exhaustMap(tick => {
        if (tick && document.visibilityState === 'hidden') return EMPTY;
        let params = new HttpParams().set('limit', this.pageSize).set('offset', query.offset);
        for (const key of ['brand_id', 'status', 'q'] as const) {
          if (query[key]) params = params.set(key, query[key]);
        }
        return this.http.get<Board>('/api/production/task-board', { params }).pipe(
          catchError((error: HttpErrorResponse) => of(error.status === 401 || error.status === 403 ? "denied" as const : null)),
        );
      }))),
      takeUntilDestroyed(this.destroyRef),
    ).subscribe(data => {
      this.failed.set(!data || data === 'denied');
      if (data === 'denied') {
        this.board.set(null);
        this.filters.set({ brand_ids: [], statuses: [] });
      } else if (data) {
        this.board.set(data);
        this.filters.set({ brand_ids: data.brand_ids, statuses: data.statuses });
      }
    });
    this.destroyRef.onDestroy(() => clearTimeout(this.searchTimer));
  }

  protected statusName(status: string): string {
    if (status === 'WAITING_FOR_SYSTEM') return 'Заблоковано системою';
    if (status === 'READY') return 'Готове до публікації';
    if (status === 'TTS_READY') return 'Озвучення готове';
    if (status === 'TTS_GENERATING') return 'Створення озвучення';
    if (status === 'STORYBOARD_REJECTED') return 'Розкадровку відхилено, потребує рішення';
    if (status === 'STORYBOARD_READY') return 'Розкадровка готова до перегляду';
    return statusLabel(status);
  }

  protected setFilter(key: 'brand_id' | 'status', value: string): void {
    clearTimeout(this.searchTimer);
    this.update({ [key]: value, q: this.searchText().trim(), offset: 0 });
  }

  protected search(text: string): void {
    this.searchText.set(text);
    clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => this.update({ q: text.trim(), offset: 0 }), 250);
  }

  protected page(direction: number): void {
    const current = this.board();
    if (current) this.update({ offset: Math.max(0, current.offset + direction * current.limit) }, false);
  }

  protected retry(): void {
    this.query.next(this.query.value);
  }

  private update(patch: Partial<Query>, clear = true): void {
    if (clear) this.board.set(null);
    this.failed.set(false);
    this.query.next({ ...this.query.value, ...patch });
  }
}
