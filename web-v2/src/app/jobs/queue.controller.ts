import { Injectable, OnDestroy, computed, inject, signal } from '@angular/core';
import { Subscription, finalize, forkJoin, timer } from 'rxjs';
import { JobsApiService } from '../core/api/jobs.api';
import { QueueApiService } from '../core/api/queue.api';
import { Job, QueueState, DeadLetterTask } from '../core/models';
import { ToastService } from '../core/services/toast.service';
import { RemoteState } from '../core/state/remote-state';

/** Shared queue polling and retry operations. Does not render a panel. */
@Injectable()
export class QueueController implements OnDestroy {
  private readonly jobsApi = inject(JobsApiService);
  private readonly queue = inject(QueueApiService);
  private readonly toast = inject(ToastService);
  private readonly subscriptions = new Subscription();
  private pollTimer: Subscription | null = null;
  private refreshPending = false;
  readonly state = new RemoteState<QueueState>({ ready: [], inflight: [] });
  readonly loaded = signal(false);
  readonly error = computed(() => this.state.error());
  readonly scheduledJobs = signal<Job[]>([]);
  readonly readyTasks = computed(() => this.state.data().ready || []);
  readonly inflightTasks = computed(() => this.state.data().inflight || []);
  readonly deadLetterTasks = signal<DeadLetterTask[]>([]);
  readonly readyCount = computed(() => this.readyTasks().length);
  readonly inflightCount = computed(() => this.inflightTasks().length);
  readonly deadLetterCount = computed(() => this.deadLetterTasks().length);
  readonly retrying = signal<string | null>(null);

  start(): void {
    this.stop();
    this.pollTimer = timer(0, 5000).subscribe(() => this.refresh());
  }

  stop(): void {
    this.pollTimer?.unsubscribe();
    this.pollTimer = null;
  }

  ngOnDestroy(): void {
    this.stop();
    this.subscriptions.unsubscribe();
  }

  refresh(): void {
    if (this.refreshPending) return;
    this.refreshPending = true;
    this.state.run(() => new Promise<QueueState>((resolve, reject) => {
      this.subscriptions.add(forkJoin({ state: this.queue.state(), tasks: this.queue.deadLetter(),
        jobs: this.jobsApi.list() }).pipe(finalize(() => { this.refreshPending = false; })).subscribe({
        next: ({ state, tasks, jobs }) => {
          this.deadLetterTasks.set(tasks);
          this.scheduledJobs.set(jobs.filter(job => job.status === 'NEW' && job.scheduled_for));
          this.loaded.set(true);
          resolve(state);
        },
        error: reject,
      }));
    }), 'Не вдалося завантажити чергу');
  }

  retryTask(taskId: string): void {
    if (this.retrying()) return;
    this.retrying.set(taskId);
    this.subscriptions.add(this.queue.retryDeadLetter(taskId)
      .pipe(finalize(() => this.retrying.set(null))).subscribe({
        next: () => {
          this.toast.show('Задачу відправлено до черги', 'success');
          this.refresh();
        },
        error: err => this.toast.show(err.message || 'Помилка повтору', 'error'),
      }));
  }
}
