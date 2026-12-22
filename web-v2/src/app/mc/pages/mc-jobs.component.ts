import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Input, HostListener, OnInit, computed, signal, OnDestroy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterModule } from '@angular/router';
import { JobsApiService } from '../../core/api/jobs.api';
import { QueueApiService } from '../../core/api/queue.api';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { Job, Brand, Workflow, JobCreate, JobPage, QueueState, DeadLetterTask } from '../../core/models';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { inStatusGroup, jobActionAllowed, statusLabel } from '../../core/presentation';
import { Subscription, timer, forkJoin, map, finalize } from 'rxjs';
import { PolicyService } from '../../core/services/policy.service';
import { RemoteState } from '../../core/state/remote-state';

@Component({
  selector: 'app-mc-jobs',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, VertepDatePipe, RouterModule, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="panel-page bg-card rounded-xl border border-border p-5" data-testid="jobs-page">
      <div class="panel-page-heading flex items-center justify-between mb-4">
        <h3 class="text-lg font-semibold text-foreground">{{ 'Завдання' | t }}</h3>
        @if (view() === 'list') {
          <button (click)="openCreateModal()" data-testid="create-job-button" [disabled]="!canCreateJob" [title]="(createJobReason || 'Створити нове завдання') | t" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed">
            {{ 'Нове завдання' | t }}
          </button>
        }
      </div>

      @if (!hideViewTabs && routePrefix !== '/mc') {
        <div class="panel-page-tabs mb-4 flex gap-2 border-b border-border">
          <button (click)="setView('list')" [class.border-b-2]="view() === 'list'" [class.border-emerald-600]="view() === 'list'" [class.text-emerald-700]="view() === 'list'" class="px-4 py-2 text-sm font-medium text-muted-foreground hover:text-foreground">{{ 'Список' | t }}</button>
          <button (click)="setView('queue')" [class.border-b-2]="view() === 'queue'" [class.border-emerald-600]="view() === 'queue'" [class.text-emerald-700]="view() === 'queue'" class="px-4 py-2 text-sm font-medium text-muted-foreground hover:text-foreground">{{ 'Черга виконання' | t }}</button>
        </div>
      }

      @if (view() === 'list') {
        <div class="panel-page-filters mb-4 grid grid-cols-1 md:grid-cols-[1fr_220px] gap-3">
          <input [(ngModel)]="search" (ngModelChange)="onSearchChange()" data-testid="jobs-search" placeholder="{{ 'Пошук за ID або темою...' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm">
          <select [(ngModel)]="statusGroup" (ngModelChange)="onGroupChange()" data-testid="jobs-status-filter" class="px-3 py-2 border border-border rounded-lg text-sm">
            <option value="">{{ 'Усі стани' | t }}</option><option value="active">{{ 'Активні' | t }}</option><option value="queued">{{ 'У черзі' | t }}</option><option value="waiting">{{ 'Очікують' | t }}</option><option value="completed">{{ 'Завершені' | t }}</option><option value="failed">{{ 'З помилкою' | t }}</option>
            <option value="paused">{{ 'Призупинено' | t }}</option><option value="cancelled">{{ 'Скасовано' | t }}</option>
          </select>
        </div>

        @if (jobsState.loading()) {
          <app-loading-state />
        } @else if (jobsState.failed()) {
          <app-error-state [message]="jobsState.error()!" (retry)="loadJobs()" />
        } @else {
          <div class="panel-page-table overflow-x-auto">
            <table role="table" class="panel-list-table w-full text-sm text-left" data-testid="jobs-table">
              <thead role="rowgroup" class="text-xs text-muted-foreground uppercase bg-slate-50">
                <tr role="row">
                  <th role="columnheader" class="px-4 py-3">ID</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Тема' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Статус' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Створено' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Дії' | t }}</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                @for (job of pagedJobs(); track job.job_id) {
                  <tr role="row" class="border-t border-slate-100">
                    <td role="cell" [attr.data-label]="'ID' | t" class="px-4 py-3 font-medium text-foreground">{{ job.job_id }}</td>
                    <td role="cell" [attr.data-label]="'Тема' | t" class="px-4 py-3 text-slate-700 max-w-xs truncate" [title]="job.topic || ''" data-testid="job-topic">{{ job.topic }}</td>
                    <td role="cell" [attr.data-label]="'Статус' | t" class="px-4 py-3">
                      <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
                        [class.bg-accent]="isActive(job.status)"
                        [class.text-emerald-700]="isActive(job.status)"
                        [class.bg-muted]="!isActive(job.status)"
                        [class.text-muted-foreground]="!isActive(job.status)">
                        {{ (jobStatusLabel(job.status)) | t }}
                      </span>
                    </td>
                    <td role="cell" [attr.data-label]="'Створено' | t" class="px-4 py-3">{{ job.created_at | vertepDate }}</td>
                    <td role="cell" [attr.data-label]="'Дії' | t" class="px-4 py-3">
                      <button (click)="openJob(job.job_id)" class="text-primary hover:text-emerald-700 text-sm font-medium mr-2">{{ 'Відкрити' | t }}</button>
                      <button (click)="editJob(job.job_id)" [disabled]="!policy.can('update_job').allowed" [title]="(policy.disabledReason('update_job') || 'Редагувати') | t" data-testid="list-edit-job" class="text-primary hover:text-blue-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Редагувати' | t }}</button>
                      @if (allowed('pause', job.status)) {
                        <button (click)="runJobAction(job.job_id, 'pause')" [disabled]="!policy.can('pause_job', job.brand_id).allowed" [title]="(policy.disabledReason('pause_job', job.brand_id) || 'Пауза') | t" data-testid="list-pause-job" class="text-primary hover:text-amber-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Пауза' | t }}</button>
                      }
                      @if (allowed('resume', job.status)) {
                        <button (click)="runJobAction(job.job_id, 'resume')" [disabled]="!policy.can('resume_job', job.brand_id).allowed" [title]="(policy.disabledReason('resume_job', job.brand_id) || 'Продовжити') | t" data-testid="list-resume-job" class="text-primary hover:text-emerald-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Продовжити' | t }}</button>
                      }
                      @if (allowed('retry', job.status)) {
                        <button (click)="restartJob(job)" [disabled]="restartingJobId() !== null || !policy.can('retry_job', job.brand_id).allowed" [title]="(policy.disabledReason('retry_job', job.brand_id) || 'Перезапустити') | t" data-testid="list-restart-job" class="text-primary hover:text-emerald-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Перезапустити' | t }}</button>
                      }
                      @if (allowed('cancel', job.status)) {
                        <button (click)="cancelJob(job.job_id)" [disabled]="!policy.can('cancel_job', job.brand_id).allowed" [title]="(policy.disabledReason('cancel_job', job.brand_id) || 'Скасувати') | t" data-testid="list-cancel-job" class="text-muted-foreground hover:text-slate-800 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Скасувати' | t }}</button>
                      }
                      <button (click)="deleteJob(job.job_id)" [disabled]="!canDeleteJob" [title]="(deleteJobReason || 'Видалити' || '') | t" class="text-destructive hover:text-red-700 text-sm font-medium disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Видалити' | t }}</button>
                    </td>
                  </tr>
                } @empty {
                  <tr role="row"><td role="cell" colspan="5" class="px-4 py-6 text-center text-muted-foreground" data-testid="jobs-empty">{{ 'Завдань не знайдено' | t }}</td></tr>
                }
              </tbody>
            </table>
          </div>
          @if (pages() > 1) {
            <div class="flex items-center justify-between mt-4">
              <button (click)="prevPage()" [disabled]="page === 1" class="px-3 py-1.5 text-sm border border-border rounded-lg disabled:opacity-50">{{ 'Назад' | t }}</button>
              <span class="text-sm text-muted-foreground">{{ 'Сторінка' | t }} {{ page }} {{ 'з' | t }} {{ pages() }}</span>
              <button (click)="nextPage()" [disabled]="page === pages()" class="px-3 py-1.5 text-sm border border-border rounded-lg disabled:opacity-50">{{ 'Вперед' | t }}</button>
            </div>
          }
        }
      } @else {
        <div class="space-y-6" data-testid="queue-page">
          <div class="flex items-center justify-between">
            <div>
              <h4 class="text-sm font-medium text-foreground">{{ 'Виконання завдань' | t }}</h4>
              <p class="text-xs text-muted-foreground">{{ 'Операційний стан scheduled, ready, inflight і dead-letter етапів життєвого циклу.' | t }}</p>
            </div>
            <button (click)="loadQueue()" class="text-sm text-primary hover:text-emerald-700 font-medium">{{ 'Оновити' | t }}</button>
          </div>

          @if (queueState.loading()) {
            <div class="space-y-3">
              @for (_ of [1,2,3]; track $index) {
                <div class="animate-pulse bg-muted rounded-lg h-16"></div>
              }
            </div>
          } @else if (queueState.failed()) {
            <p class="text-sm text-destructive" data-testid="queue-error">{{ (queueError()) | t }}</p>
          } @else {
            <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
              <div class="bg-slate-50 rounded-lg p-4">
                <p class="text-xs text-muted-foreground">{{ 'Відкладені' | t }}</p>
                <p class="text-2xl font-bold text-foreground">{{ scheduledJobs().length }}</p>
              </div>
              <div class="bg-slate-50 rounded-lg p-4">
                <p class="text-xs text-muted-foreground">{{ 'Готові' | t }}</p>
                <p class="text-2xl font-bold text-foreground">{{ readyCount() }}</p>
              </div>
              <div class="bg-slate-50 rounded-lg p-4">
                <p class="text-xs text-muted-foreground">{{ 'В обробці' | t }}</p>
                <p class="text-2xl font-bold text-foreground">{{ inflightCount() }}</p>
              </div>
              <div class="bg-slate-50 rounded-lg p-4">
                <p class="text-xs text-muted-foreground">{{ 'Потребують втручання' | t }}</p>
                <p class="text-2xl font-bold text-destructive">{{ deadLetterCount() }}</p>
              </div>
            </div>

            @if (scheduledJobs().length > 0) {
              <div class="mb-6">
                <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Відкладені завдання' | t }}</h4>
                <div class="space-y-2">
                  @for (job of scheduledJobs(); track job.job_id) {
                    <div class="bg-slate-50 rounded-lg p-3 flex items-center justify-between">
                      <div>
                        <span class="text-sm font-medium text-foreground">{{ job.topic }}</span>
                        <p class="text-xs text-muted-foreground">ID: {{ job.job_id }} {{ '· Заплановано:' | t }} {{ job.scheduled_for | vertepDate }}</p>
                      </div>
                      <a [routerLink]="[routePrefix + '/jobs', job.job_id]" class="text-xs text-primary hover:text-emerald-700 font-medium">{{ 'Відкрити' | t }}</a>
                    </div>
                  }
                </div>
              </div>
            }

            @if (readyTasks().length > 0) {
              <div class="mb-6">
                <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Готові до виконання' | t }}</h4>
                <div class="space-y-2">
                  @for (task of readyTasks(); track task.task_id) {
                    <div class="bg-slate-50 rounded-lg p-3 flex items-center justify-between">
                      <div>
                        <span class="text-sm font-medium text-foreground">{{ task.task }}</span>
                        <p class="text-xs text-muted-foreground">{{ 'Задача:' | t }} {{ task.task_id }} {{ '· Сцена:' | t }} {{ task.scene_id }}</p>
                      </div>
                      <a [routerLink]="[routePrefix + '/jobs', task.job_id]" class="text-xs text-primary hover:text-emerald-700 font-medium">{{ 'Відкрити' | t }}</a>
                    </div>
                  }
                </div>
              </div>
            }

            @if (inflightTasks().length > 0) {
              <div class="mb-6">
                <h4 class="text-sm font-medium text-foreground mb-2">{{ 'В процесі виконання' | t }}</h4>
                <div class="space-y-2">
                  @for (task of inflightTasks(); track task.task_id) {
                    <div class="bg-slate-50 rounded-lg p-3 flex items-center justify-between">
                      <div>
                        <span class="text-sm font-medium text-foreground">{{ task.task }}</span>
                        <p class="text-xs text-muted-foreground">{{ 'Задача:' | t }} {{ task.task_id }} {{ '· Сцена:' | t }} {{ task.scene_id }}</p>
                      </div>
                      <a [routerLink]="[routePrefix + '/jobs', task.job_id]" class="text-xs text-primary hover:text-emerald-700 font-medium">{{ 'Відкрити' | t }}</a>
                    </div>
                  }
                </div>
              </div>
            }

            @if (deadLetterTasks().length > 0) {
              <div class="mb-6">
                <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Dead-letter задачі' | t }}</h4>
                <div class="space-y-2">
                  @for (task of deadLetterTasks(); track task.task_id) {
                    <div class="bg-destructive/10 border border-red-200 rounded-lg p-3 flex items-center justify-between">
                      <div>
                        <p class="text-sm font-medium text-foreground">{{ task.job_id }}</p>
                        <p class="text-xs text-muted-foreground">Task: {{ task.task_id }} {{ '· Сцена:' | t }} {{ task.scene_id }}</p>
                        <p class="text-xs text-destructive">{{ task.error }}</p>
                      </div>
                      <div class="flex gap-2">
                        <a [routerLink]="[routePrefix + '/jobs', task.job_id]" class="text-xs text-primary hover:text-emerald-700 font-medium">{{ 'Відкрити' | t }}</a>
                        <button (click)="retryTask(task.task_id)" [disabled]="retrying() === task.task_id" class="text-xs px-3 py-2 bg-red-600 text-primary-foreground rounded-lg hover:bg-red-700 disabled:opacity-50">
                          {{ (retrying() === task.task_id ? 'Повтор...' : 'Повторити') | t }}
                        </button>
                      </div>
                    </div>
                  }
                </div>
              </div>
            } @else if (readyTasks().length === 0 && inflightTasks().length === 0 && !scheduledJobs().length) {
              <p class="text-sm text-muted-foreground">{{ 'Черга порожня' | t }}</p>
            }
          }
        </div>
      }
    </div>

    <!-- Create Job Modal -->
    <div *ngIf="showCreateModal" data-testid="create-job-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div class="bg-card rounded-xl p-6 w-full max-w-lg mx-4">
        <h3 class="text-lg font-semibold text-foreground mb-4">{{ 'Нове завдання' | t }}</h3>
        <div class="space-y-4">
          @if (jobResourcesLoading()) {
            <app-loading-state />
          }
          @if (charactersState.failed()) {
            <app-error-state data-testid="job-characters-error" [message]="'Не вдалося завантажити персонажів' | t" (retry)="loadCharacters()" />
          }
          @if (brandsState.failed()) {
            <app-error-state data-testid="job-brands-error" [message]="'Не вдалося завантажити бренди' | t" (retry)="loadBrands()" />
          }
          @if (workflowsState.failed()) {
            <app-error-state data-testid="job-workflows-error" [message]="'Не вдалося завантажити workflow' | t" (retry)="loadWorkflows()" />
          }
          <div>
            <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Тема' | t }}</label>
            <input [(ngModel)]="newJob.topic" data-testid="job-topic-input" placeholder="{{ 'Наприклад, Історія про діда Самогонщика' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Персонаж' | t }}</label>
              <select [(ngModel)]="newJob.character_id" data-testid="job-character-select" [disabled]="!charactersState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="">{{ 'За замовчуванням' | t }}</option>
                @for (character of characters(); track character.id) {
                  <option [value]="character.id">{{ character.name }} ({{ character.id }})</option>
                }
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Бренд' | t }}</label>
              <select [(ngModel)]="newJob.brand_id" data-testid="job-brand-select" [disabled]="!brandsState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="">{{ 'За замовчуванням' | t }}</option>
                @for (brand of brands(); track brand.id) {
                  <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                }
              </select>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Пріоритет (1-10)' | t }}</label>
              <input type="number" [(ngModel)]="newJob.priority" min="1" max="10" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Тип завдання' | t }}</label>
              <select [(ngModel)]="newJob.task_type" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="image">{{ 'Зображення' | t }}</option>
                <option value="video">{{ 'Відео' | t }}</option>
              </select>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">Workflow</label>
              <select [(ngModel)]="newJob.workflow" data-testid="job-workflow-select" [disabled]="!workflowsState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="">{{ 'Без workflow' | t }}</option>
                @for (workflow of workflows(); track workflow.kind + '/' + workflow.name) {
                  <option [value]="'workflows/' + workflow.kind + '/' + workflow.name">{{ workflow.kind }}/{{ workflow.name }}</option>
                }
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Співвідношення сторін' | t }}</label>
              <select [(ngModel)]="newJob.aspect_ratio" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="16:9">16:9</option>
                <option value="9:16">9:16</option>
              </select>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Вихідний preset' | t }}</label>
              <select [(ngModel)]="newJob.output_preset" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="youtube">YouTube</option>
                <option value="tiktok">TikTok</option>
                <option value="instagram">Instagram</option>
                <option value="facebook">Facebook</option>
              </select>
            </div>
            <div class="flex items-center gap-2">
              <input type="checkbox" [(ngModel)]="newJobScheduled" id="scheduled">
              <label for="scheduled" class="text-sm text-slate-700">{{ 'Запланувати' | t }}</label>
            </div>
          </div>

          <div *ngIf="newJobScheduled">
            <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Дата та час' | t }}</label>
            <input type="datetime-local" [(ngModel)]="newJobDate" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button (click)="showCreateModal = false" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Скасувати' | t }}</button>
          <button (click)="createJob()" data-testid="job-create-submit" [disabled]="creating || !jobResourcesReady()" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">{{ (creating ? 'Створення...' : 'Створити') | t }}</button>
        </div>
      </div>
    </div>
  `,
})
export class McJobsComponent implements OnInit, OnDestroy {
  @Input() hideViewTabs = false;
  view = signal<'list' | 'queue'>('list');
  pagedJobs = signal<Job[]>([]);
  total = signal(0);
  pages = signal(1);
  jobsState = new RemoteState<JobPage | undefined>(undefined);
  loading = signal(false);
  error = signal<string | null>(null);
  showCreateModal = false;
  creating = false;
  search = '';
  page = 1;
  pageSize = 10;

  readonly charactersState = new RemoteState<{ id: string; name: string }[]>([]);
  readonly brandsState = new RemoteState<Brand[]>([]);
  readonly workflowsState = new RemoteState<Workflow[]>([]);
  readonly characters = this.charactersState.data;
  readonly brands = this.brandsState.data;
  readonly workflows = this.workflowsState.data;
  readonly jobResourcesLoading = computed(() =>
    this.charactersState.loading() || this.brandsState.loading() || this.workflowsState.loading());
  readonly jobResourcesReady = computed(() =>
    this.charactersState.ready() && this.brandsState.ready() && this.workflowsState.ready());

  newJob: Partial<JobCreate> = {
    topic: '',
    character_id: '',
    priority: 5,
    task_type: 'image',
    brand_id: '',
    aspect_ratio: '16:9',
    output_preset: 'youtube',
    workflow: '',
  };
  newJobScheduled = false;
  newJobDate = '';

  statusGroup = '';

  queueState = new RemoteState<QueueState>({ scheduled: [], ready: [], inflight: [], deadLetter: [] } as unknown as QueueState);
  queueLoading = signal(false);
  queueError = signal<string | null>(null);
  scheduledJobs = signal<Job[]>([]);
  readyTasks = signal<QueueState['ready']>([]);
  inflightTasks = signal<QueueState['inflight']>([]);
  deadLetterTasks = signal<DeadLetterTask[]>([]);
  readyCount = signal(0);
  inflightCount = signal(0);
  deadLetterCount = signal(0);
  retrying = signal<string | null>(null);
  restartingJobId = signal<string | null>(null);
  private queueSubs = new Subscription();
  private pollTimer: Subscription | null = null;

  constructor(private jobsApi: JobsApiService, private queue: QueueApiService, private resources: ResourcesApiService, private toast: ToastService, private confirm: ConfirmService, private router: Router, private route: ActivatedRoute, public policy: PolicyService) {}

  get canCreateJob(): boolean { return this.policy.can('create_job').allowed; }
  get createJobReason(): string | null { return this.policy.disabledReason('create_job'); }
  get canDeleteJob(): boolean { return this.policy.can('delete_job').allowed; }
  get deleteJobReason(): string | null { return this.policy.disabledReason('delete_job'); }

  ngOnInit(): void {
    this.queueSubs.add(this.route.queryParamMap.subscribe(params => {
      const isQueuePath = this.route.snapshot.url.some(s => s.path === 'queue');
      this.view.set(params.get('tab') === 'queue' || isQueuePath ? 'queue' : 'list');
      const group = params.get('group') || '';
      if (this.statusGroup !== group) this.page = 1;
      this.statusGroup = group;
      this.loadJobs();
      if (this.view() === 'queue') this.startQueuePolling();
      else this.stopQueuePolling();
    }));
    this.loadCharacters();
    this.loadBrands();
    this.loadWorkflows();
  }

  ngOnDestroy(): void {
    this.queueSubs.unsubscribe();
    if (this.pollTimer) {
      this.pollTimer.unsubscribe();
    }
  }

  get routePrefix(): string {
    return panelRoutePrefix(this.router.url);
  }

  applyView(v: 'list' | 'queue'): void {
    this.view.set(v);
    if (v === 'queue') this.startQueuePolling();
    else this.stopQueuePolling();
  }

  setView(v: 'list' | 'queue'): void {
    if (this.routePrefix === '/v3') {
      this.applyView(v);
      void this.router.navigate(['/v3/jobs'], {
        queryParams: { ...this.route.snapshot.queryParams, tab: v },
        replaceUrl: true,
      });
      return;
    }
    void this.router.navigate([this.routePrefix + (v === 'queue' ? '/queue' : '/jobs')], {
      queryParams: { ...this.route.snapshot.queryParams, tab: null },
    });
  }

  startQueuePolling(): void {
    this.stopQueuePolling();
    this.loadQueue();
    this.pollTimer = timer(0, 5000).subscribe(() => this.loadQueue());
  }

  stopQueuePolling(): void {
    if (this.pollTimer) {
      this.pollTimer.unsubscribe();
      this.pollTimer = null;
    }
  }

  onSearchChange(): void {
    this.page = 1;
    this.loadJobs();
  }

  onGroupChange(): void {
    this.page = 1;
    this.loadJobs();
  }

  loadJobs(): void {
    this.jobsState.run(() => {
      return this.jobsApi.listPage({ statusGroup: this.statusGroup || undefined, search: this.search || undefined, page: this.page, perPage: this.pageSize }).toPromise();
    }, 'Не вдалося завантажити завдання');
    // Legacy signals kept for compatibility during migration
    this.loading.set(true);
    this.error.set(null);
    this.jobsApi.listPage({ statusGroup: this.statusGroup || undefined, search: this.search || undefined, page: this.page, perPage: this.pageSize }).subscribe({
      next: (result) => {
        if (Array.isArray(result)) {
          this.pagedJobs.set(result);
          this.total.set(result.length);
          this.pages.set(Math.max(1, Math.ceil(result.length / this.pageSize)));
        } else {
          this.pagedJobs.set(result.items || []);
          this.total.set(result.total || 0);
          this.pages.set(Math.max(1, result.pages || 1));
        }
        this.loading.set(false);
      },
      error: (err) => {
        this.error.set(err.message);
        this.loading.set(false);
      },
    });
  }

  loadCharacters(): void {
    this.charactersState.run(() => this.resources.characterCatalog().pipe(
      map(({ items }) => items
        .filter(character => (character.active ?? character.enabled) !== false)
        .flatMap(character => character.id ? [{ id: character.id, name: character.name }] : [])),
    ), 'Не вдалося завантажити персонажів');
  }

  loadBrands(): void {
    this.brandsState.run(() => this.resources.brands(), 'Не вдалося завантажити бренди');
  }

  loadWorkflows(): void {
    this.workflowsState.run(() => this.resources.workflows(), 'Не вдалося завантажити workflow');
  }

  loadQueue(): void {
    this.queueLoading.set(true);
    this.queueError.set(null);
    this.queueState.run(() => new Promise<QueueState>((resolve, reject) => {
      this.queueSubs.add(forkJoin({ state: this.queue.state(),
        tasks: this.queue.deadLetter(), jobs: this.jobsApi.list() }).subscribe({
          next: ({state, tasks, jobs}) => {
            this.readyTasks.set(state.ready || []);
            this.inflightTasks.set(state.inflight || []);
            this.readyCount.set((state.ready || []).length);
            this.inflightCount.set((state.inflight || []).length);
            this.deadLetterTasks.set(tasks);
            this.deadLetterCount.set(tasks.length);
            this.scheduledJobs.set(jobs.filter(j => j.status === 'NEW' && j.scheduled_for));
            this.queueLoading.set(false);
            resolve(state);
          },
          error: (err) => {
            this.queueError.set(err.message || 'Не вдалося завантажити чергу');
            this.queueLoading.set(false);
            reject(err);
          },
        }));
    }), 'Не вдалося завантажити чергу');
  }

  retryTask(taskId: string): void {
    this.retrying.set(taskId);
    this.queueSubs.add(
      this.queue.retryDeadLetter(taskId).subscribe({
        next: () => {
          this.toast.show('Задачу відправлено до черги', 'success');
          this.loadQueue();
          this.retrying.set(null);
        },
        error: (err) => {
          this.toast.show(err.message || 'Помилка повтору', 'error');
          this.retrying.set(null);
        },
      }),
    );
  }

  isActive(status: string): boolean {
    return inStatusGroup(status, 'active');
  }

  jobStatusLabel(status: string): string { return statusLabel(status); }

  @HostListener('document:keydown.escape', ['$event'])
  onCreateModalEscape(event: Event): void {
    if (!this.showCreateModal || event.defaultPrevented) return;
    event.preventDefault();
    this.showCreateModal = false;
  }

  openCreateModal(): void {
    this.newJob = {
      topic: '',
      character_id: '',
      priority: 5,
      task_type: 'image',
      brand_id: '',
      aspect_ratio: '16:9',
      output_preset: 'youtube',
      workflow: '',
    };
    this.newJobScheduled = false;
    this.newJobDate = '';
    this.showCreateModal = true;
  }

  createJob(): void {
    if (!this.jobResourcesReady() || !this.newJob.topic?.trim()) return;
    this.creating = true;
    const payload: JobCreate = {
      topic: this.newJob.topic,
      character_id: this.newJob.character_id || undefined,
      priority: this.newJob.priority || 5,
      task_type: this.newJob.task_type || 'image',
      brand_id: this.newJob.brand_id || undefined,
      aspect_ratio: this.newJob.aspect_ratio || '16:9',
      output_preset: this.newJob.output_preset || 'youtube',
      workflow: this.newJob.workflow || undefined,
      scheduled_for: this.newJobScheduled && this.newJobDate ? this.newJobDate : undefined,
    };
    this.jobsApi.create(payload).subscribe({
      next: () => {
        this.showCreateModal = false;
        this.loadJobs();
        this.toast.show('Завдання створено', 'success');
      },
      error: (err) => {
        this.error.set(err.message);
        this.creating = false;
        this.toast.show(err.message || 'Помилка створення', 'error');
      },
    });
  }

  openJob(id: string): void {
    this.router.navigate([this.routePrefix + '/jobs', id]);
  }

  allowed(action: string, status: string): boolean { return jobActionAllowed(action, status); }

  editJob(id: string): void {
    this.router.navigate([this.routePrefix + '/jobs', id], { queryParams: { edit: '1' } });
  }

  runJobAction(id: string, action: 'pause' | 'resume' | 'cancel'): void {
    const call = action === 'pause' ? this.jobsApi.pause(id) : action === 'resume' ? this.jobsApi.resume(id) : this.jobsApi.cancel(id);
    call.subscribe({
      next: () => { this.loadJobs(); this.toast.show(action === 'pause' ? 'Завдання призупинено' : action === 'resume' ? 'Завдання продовжено' : 'Завдання скасовано', 'success'); },
      error: (err) => this.toast.show(err.message || 'Помилка дії', 'error'),
    });
  }

  restartJob(job: Job): void {
    if (this.restartingJobId() !== null || !this.allowed('retry', job.status) || !this.policy.can('retry_job', job.brand_id).allowed) return;
    this.restartingJobId.set(job.job_id);
    this.confirm.confirm({ title: 'Повторити завдання', message: 'Спробувати виконати завдання ще раз?' }).subscribe((ok) => {
      if (!ok || !this.policy.can('retry_job', job.brand_id).allowed) {
        this.restartingJobId.set(null);
        return;
      }
      this.jobsApi.retry(job.job_id).pipe(finalize(() => this.restartingJobId.set(null))).subscribe({
        next: (updated) => {
          this.loadJobs();
          this.toast.show(updated.status === 'FAILED' ? 'Помилка дії' : 'Завдання передано на повтор', updated.status === 'FAILED' ? 'error' : 'success');
        },
        error: (err) => this.toast.show(err.message || 'Помилка дії', 'error'),
      });
    });
  }

  cancelJob(id: string): void {
    this.confirm.confirm({ title: 'Скасувати завдання', message: `Скасувати ${id}?` }).subscribe((ok) => { if (ok) this.runJobAction(id, 'cancel'); });
  }

  deleteJob(id: string): void {
    this.confirm.confirm({ title: 'Видалити завдання', message: `Ви впевнені, що хочете видалити ${id}?` }).subscribe((ok) => {
      if (!ok) return;
      this.jobsApi.delete(id).subscribe({
        next: () => {
          this.loadJobs();
          this.toast.show('Завдання видалено', 'success');
        },
        error: (err) => this.toast.show(err.message || 'Помилка видалення', 'error'),
      });
    });
  }

  prevPage(): void {
    if (this.page > 1) {
      this.page--;
      this.loadJobs();
    }
  }

  nextPage(): void {
    if (this.page < this.pages()) {
      this.page++;
      this.loadJobs();
    }
  }
}
