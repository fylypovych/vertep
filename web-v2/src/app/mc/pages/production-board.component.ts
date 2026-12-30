import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { DatePipe, NgTemplateOutlet } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import { BehaviorSubject, EMPTY, Observable, catchError, exhaustMap, finalize, map, of, switchMap, throwError, timer } from 'rxjs';
import { jobActionAllowed, statusLabel } from '../../core/presentation';
import { JobsApiService } from '../../core/api/jobs.api';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { JobThumbnailComponent } from '../../shared/job-thumbnail.component';
import { I18nService } from '../../core/i18n/i18n.service';
import { Job } from '../../core/models';

const LANES = {
  planned: 'Заплановано / наступний етап',
  active: 'У роботі',
  decision: 'Очікує погодження',
  terminal: 'Завершено / скасовано',
  failed: 'Помилка',
} as const;

type LaneId = keyof typeof LANES;
type Action = 'approve' | 'resume' | 'pause' | 'retry' | 'cancel';
const ACTIONS: ReadonlyArray<{ id: Action; label: string; title: string }> = [
  { id: 'approve', label: 'Погодити', title: 'Погодити завдання' },
  { id: 'resume', label: 'Продовжити', title: 'Продовжити завдання' },
  { id: 'pause', label: 'Призупинити', title: 'Призупинити завдання' },
  { id: 'retry', label: 'Перезапустити', title: 'Перезапустити завдання' },
  { id: 'cancel', label: 'Скасувати', title: 'Скасувати завдання' },
];
/** Dropping a card on a column asks for the action that leads there; CORE has no free status change. */
const DROP_ACTIONS: Partial<Record<LaneId, readonly Action[]>> = {
  planned: ['pause', 'retry', 'resume'], active: ['approve', 'resume', 'retry'], decision: ['resume'], terminal: ['cancel'],
};
type Card = { job_id: string; topic: string; brand_id: string; status: string;
  updated_at: string; action_revision?: string; preview_artifact_id?: string; worker: { node_name: string } | null;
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
  imports: [DatePipe, JobThumbnailComponent, NgTemplateOutlet, RouterLink, TPipe],
  templateUrl: './production-board.component.html',
  styleUrl: './production-board.component.css',
})
export class ProductionBoardComponent {
  private readonly http = inject(HttpClient);
  private readonly jobs = inject(JobsApiService);
  private readonly confirm = inject(ConfirmService);
  private readonly policy = inject(PolicyService);
  private readonly i18n = inject(I18nService);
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
  protected readonly dragged = signal<{ card: Card; lane: LaneId } | null>(null);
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

  protected actions(card: Card) {
    return this.failed() ? [] : ACTIONS.filter(action => this.allowed(card, action.id));
  }

  protected run(card: Card, action: Action): void {
    const option = ACTIONS.find(item => item.id === action);
    if (!option || !card.action_revision || this.pending() || !this.current(card, action)) return;
    this.pending.set(true);
    this.actionMessage.set('');
    this.actionError.set('');
    // The approval names the version read here, so CORE refuses one created after the question.
    const job$: Observable<Job | null> = action === 'approve' ? this.jobs.get(card.job_id) : of(null);
    job$.pipe(
      switchMap(job => {
        if (job && job.status !== card.status) throw { status: 412 };
        return this.confirm.confirm({ title: option.title, message: this.question(card, action, job) }).pipe(map(ok => ({ ok, job })));
      }),
      switchMap(({ ok, job }) => {
        if (!ok) return EMPTY;
        if (!this.current(card, action)) {
          this.actionError.set('Стан завдання або доступ змінилися. Оновіть дошку й повторіть дію.');
          return EMPTY;
        }
        // CORE owns lifecycle transitions and authorization. Never move a card optimistically.
        return action === 'approve' ? this.approve(job!) : this.jobs[action](card.job_id, card.action_revision);
      }),
      takeUntilDestroyed(this.destroyRef),
      finalize(() => this.pending.set(false)),
    ).subscribe({
      next: () => {
        this.actionMessage.set('Дію виконано. Оновлюємо дошку.');
        this.retry();
      },
      error: (error: { status?: number }) => {
        this.actionError.set(error.status === 412 || error.status === 403
          ? 'Стан завдання або доступ змінилися. Оновіть дошку й повторіть дію.'
          : 'Не вдалося виконати дію. Перевірте поточний стан завдання.');
        this.retry();
      },
    });
  }

  private question(card: Card, action: Action, job: Job | null): string {
    const target = `«${card.topic}» · ${card.job_id}`;
    const detail = action === 'resume' && card.status === 'CANCELLED' ? 'Завдання повернеться на етап, на якому його скасовано.'
      : !job ? '' : job.status.startsWith('SCRIPT') ? 'Буде погоджено сценарій.'
      : job.status.startsWith('STORYBOARD') ? 'Буде погоджено розкадровку.'
      : job.status.startsWith('VIDEO') ? 'Буде погоджено готове відео. Якщо для каналу ввімкнено автопублікацію, його буде опубліковано.'
      : '';
    return detail ? `${target}. ${this.i18n.t(detail)}` : target;
  }

  private approve(job: Job): Observable<Job> {
    if (job.status === 'SCRIPT_PENDING_APPROVAL') return this.jobs.approveScript(job.job_id, job.version);
    if (job.status === 'VIDEO_PENDING_APPROVAL') {
      const version = job.active_video_version;
      const reviewed = job.video_versions?.find(item => item.version === version);
      return version ? this.jobs.approveVideo(job.job_id, version, reviewed?.sha256) : throwError(() => ({ status: 409 }));
    }
    if (job.status === 'PENDING_APPROVAL') return this.jobs.approve(job.job_id, job.version);
    return job.active_storyboard_version
      ? this.jobs.approveStoryboard(job.job_id, job.active_storyboard_version, job.active_image_version)
      : throwError(() => ({ status: 409 }));
  }

  protected dragStart(card: Card, lane: LaneId, event: DragEvent): void {
    event.dataTransfer?.setData('text/plain', card.job_id);  // Firefox starts no drag without data
    this.dragged.set({ card, lane });
  }

  protected dropAction(lane: LaneId): Action | undefined {
    const drag = this.dragged();
    // A paused task was not waiting for a decision; a cancelled one may have been.
    if (!drag || drag.lane === lane || (lane === 'decision' && drag.card.status !== 'CANCELLED')) return undefined;
    return DROP_ACTIONS[lane]?.find(action => this.allowed(drag.card, action));
  }

  protected drop(lane: LaneId, event: DragEvent): void {
    const drag = this.dragged();
    if (!drag) return;
    event.preventDefault();
    const action = this.dropAction(lane);
    this.dragged.set(null);
    if (drag.lane === lane) return;
    if (action) { this.run(drag.card, action); return; }
    this.actionMessage.set('');
    this.actionError.set('Цю картку не можна перенести сюди: для завдання немає такої дії.');
  }

  private allowed(card: Card, action: Action): boolean {
    const possible = action === 'approve'
      ? card.status !== 'READY' && (jobActionAllowed('approve', card.status) || jobActionAllowed('video_approve', card.status))
      : jobActionAllowed(action, card.status);
    return !!card.action_revision && possible && this.policy.can(action + '_job', card.brand_id).allowed;
  }

  private current(card: Card, action: Action): boolean {
    if (this.failed() || !this.allowed(card, action)) return false;
    return this.board()?.lanes.some(lane => lane.cards.some(now =>
      now.job_id === card.job_id && now.brand_id === card.brand_id && now.status === card.status
      && now.action_revision === card.action_revision)) ?? false;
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
