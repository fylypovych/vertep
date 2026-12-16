import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { DatePipe, NgTemplateOutlet } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { BehaviorSubject, EMPTY, catchError, exhaustMap, finalize, of, switchMap, timer } from 'rxjs';
import { jobActionAllowed, statusLabel } from '../../core/presentation';
import { JobsApiService } from '../../core/api/jobs.api';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { TPipe } from '../../core/i18n/t.pipe';

const LANES = {
  planned: 'Заплановано / наступний етап',
  active: 'У роботі',
  decision: 'Потребує рішення / на паузі',
  terminal: 'Завершено / скасовано',
  failed: 'Помилка',
} as const;

type LaneId = keyof typeof LANES;
type Action = 'pause' | 'resume' | 'retry' | 'cancel';
const ACTIONS: ReadonlyArray<{ id: Action; label: string; lane: LaneId }> = [
  { id: 'pause', label: 'Призупинити', lane: 'decision' },
  { id: 'resume', label: 'Продовжити', lane: 'planned' },
  { id: 'retry', label: 'Перезапустити', lane: 'planned' },
  { id: 'cancel', label: 'Скасувати', lane: 'terminal' },
];
type Card = { job_id: string; topic: string; brand_id: string; status: string;
  updated_at: string; worker: { node_name: string } | null;
  assignments?: { task_id: string; node_name: string }[];
  progress?: { stage?: string; attempt?: number; ready_scenes?: number; total_scenes?: number };
  failure?: { status: string; at: string; attempt?: number; summary?: string };
};
type CardPage = { cards: Card[]; total: number };
type Lane = CardPage & { id: LaneId };
type Board = { lanes: Lane[]; unknown: CardPage; brand_ids: string[]; statuses: string[];
  observed_at: string; offset: number; limit: number };
type Query = { brand_id: string; status: string; q: string; offset: number };

@Component({
  selector: 'app-production-board',
  imports: [DatePipe, NgTemplateOutlet, RouterLink, TPipe],
  templateUrl: './production-board.component.html',
  styleUrl: './production-board.component.css',
})
export class ProductionBoardComponent {
  private readonly http = inject(HttpClient);
  private readonly jobs = inject(JobsApiService);
  private readonly confirm = inject(ConfirmService);
  private readonly policy = inject(PolicyService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly query = new BehaviorSubject<Query>({ brand_id: '', status: '', q: '', offset: 0 });
  private readonly pageSize = 20;
  private searchTimer?: ReturnType<typeof setTimeout>;
  protected readonly searchText = signal('');
  protected readonly board = signal<Board | null>(null);
  protected readonly filters = signal<{ brand_ids: string[]; statuses: string[] }>({ brand_ids: [], statuses: [] });
  protected readonly failed = signal(false);
  protected readonly pending = signal(false);
  protected readonly actionMessage = signal('');
  protected readonly actionError = signal('');
  protected readonly dragging = signal<{ card: Card; source: LaneId } | null>(null);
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

  protected editable(card: Card): boolean {
    return !this.failed() && this.policy.can('update_job', card.brand_id).allowed;
  }

  protected actions(card: Card) {
    return this.failed() ? [] : ACTIONS.filter(action => this.allowed(card, action.id));
  }

  protected startDrag(event: DragEvent, card: Card, source: LaneId | null): void {
    if (!source || this.pending() || !this.actions(card).some(action => action.lane !== source)) {
      event.preventDefault();
      return;
    }
    this.dragging.set({ card, source });
    if (event.dataTransfer) {
      // Only local component state authorizes a drop; ignore arbitrary external drags.
      event.dataTransfer.setData('text/plain', card.job_id);
      event.dataTransfer.effectAllowed = 'move';
    }
  }

  protected dropAction(lane: LaneId): Action | null {
    const drag = this.dragging();
    if (!drag || drag.source === lane || this.pending()) return null;
    return this.actions(drag.card).find(action => action.lane === lane)?.id ?? null;
  }

  protected dragOver(event: DragEvent, lane: LaneId): void {
    if (!this.dropAction(lane)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
  }

  protected drop(event: DragEvent, lane: LaneId): void {
    const drag = this.dragging();
    const action = this.dropAction(lane);
    this.dragging.set(null);
    if (!drag || !action) return;
    event.preventDefault();
    this.run(drag.card, action);
  }

  protected run(card: Card, action: Action): void {
    if (this.pending() || !this.current(card, action)) return;
    this.pending.set(true);
    this.actionMessage.set('');
    this.actionError.set('');
    const confirmation = action === 'cancel'
      ? this.confirm.confirm({ title: 'Скасувати завдання', message: `Скасувати ${card.job_id}?` })
      : action === 'retry'
        ? this.confirm.confirm({ title: 'Перезапустити завдання', message: `Спробувати виконати ${card.job_id} ще раз?` })
        : of(true);
    confirmation.pipe(
      switchMap(ok => {
        if (!ok) return EMPTY;
        if (!this.current(card, action)) {
          this.actionError.set('Стан завдання або доступ змінилися. Оновіть дошку й повторіть дію.');
          return EMPTY;
        }
        // CORE owns lifecycle transitions and authorization. Never move a card optimistically.
        return this.jobs[action](card.job_id);
      }),
      takeUntilDestroyed(this.destroyRef),
      finalize(() => this.pending.set(false)),
    ).subscribe({
      next: () => {
        this.actionMessage.set(`Дію для ${card.job_id} виконано. Оновлюємо дошку.`);
        this.retry();
      },
      error: () => {
        this.actionError.set(`Не вдалося виконати дію для ${card.job_id}. Перевірте поточний стан завдання.`);
        this.retry();
      },
    });
  }

  private allowed(card: Card, action: Action): boolean {
    return jobActionAllowed(action, card.status) && this.policy.can(action + '_job', card.brand_id).allowed;
  }

  private current(card: Card, action: Action): boolean {
    if (this.failed() || !this.allowed(card, action)) return false;
    return this.board()?.lanes.some(lane => lane.cards.some(now =>
      now.job_id === card.job_id && now.brand_id === card.brand_id && now.status === card.status)) ?? false;
  }

  protected stageName(stage: string): string {
    return ({
      SCRIPT: 'Сценарій', ASSETS: 'Матеріали', TTS: 'Озвучення',
      ASSEMBLY: 'Складання відео', PUBLISH: 'Публікація',
    } as Record<string, string>)[stage] || stage;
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
