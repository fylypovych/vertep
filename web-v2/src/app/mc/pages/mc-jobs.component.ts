import { TPipe } from '../../core/i18n/t.pipe';
import { Component, HostListener, OnInit, computed, signal, OnDestroy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterModule } from '@angular/router';
import { JobsApiService } from '../../core/api/jobs.api';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { Job, Brand, Workflow, JobCreate, JobPage } from '../../core/models';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { computeJobStatistics, inStatusGroup, jobActionAllowed, statusLabel } from '../../core/presentation';
import { Subscription, map, finalize } from 'rxjs';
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
        <div class="flex flex-wrap gap-2">
          <a routerLink="/mc/queue" class="rounded-lg border border-border px-3 py-2 text-sm font-medium hover:bg-muted">{{ 'Черга виконання' | t }}</a>
          <button (click)="openCreateModal()" data-testid="create-job-button" [disabled]="!canCreateJob" [title]="(createJobReason || 'Створити нове завдання') | t" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50 disabled:cursor-not-allowed">{{ 'Нове завдання' | t }}</button>
        </div>
      </div>
        @if (jobsState.ready()) {
          <section [attr.aria-label]="'Статистика' | t" class="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-4" data-testid="jobs-summary">
            <article class="rounded-xl border border-border bg-muted/50 p-3"><p class="text-xs text-muted-foreground">{{ 'Усього за фільтром' | t }}</p><strong class="text-xl">{{ total() }}</strong></article>
            <article class="rounded-xl border border-border bg-muted/50 p-3"><p class="text-xs text-muted-foreground">{{ 'Активні' | t }} · {{ 'На сторінці' | t }}</p><strong class="text-xl">{{ pageStatistics().active }}</strong></article>
            <article class="rounded-xl border border-border bg-muted/50 p-3"><p class="text-xs text-muted-foreground">{{ 'У черзі' | t }} · {{ 'На сторінці' | t }}</p><strong class="text-xl">{{ pageStatistics().queued }}</strong></article>
            <article class="rounded-xl border border-border bg-muted/50 p-3"><p class="text-xs text-muted-foreground">{{ 'З помилкою' | t }} · {{ 'На сторінці' | t }}</p><strong class="text-xl text-destructive">{{ pageStatistics().failed }}</strong></article>
          </section>
        }
        <div class="panel-page-filters mb-4 grid grid-cols-1 md:grid-cols-[1fr_220px] gap-3">
          <input [(ngModel)]="search" (ngModelChange)="onSearchChange()" data-testid="jobs-search" placeholder="{{ 'Пошук за ID або темою...' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary text-sm">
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
              <thead role="rowgroup" class="text-xs text-muted-foreground uppercase bg-secondary">
                <tr role="row">
                  <th role="columnheader" class="px-4 py-3">ID</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Тема' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Пріоритет' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Прогрес' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Статус' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Створено' | t }}</th>
                  <th role="columnheader" class="px-4 py-3">{{ 'Дії' | t }}</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                @for (job of pagedJobs(); track job.job_id) {
                  <tr role="row" class="border-t border-border">
                    <td role="cell" [attr.data-label]="'ID' | t" class="px-4 py-3 font-medium text-foreground">{{ job.job_id }}</td>
                    <td role="cell" [attr.data-label]="'Тема' | t" class="px-4 py-3 text-foreground max-w-xs truncate" [title]="job.topic || ''" data-testid="job-topic">{{ job.topic }}</td>
                    <td role="cell" [attr.data-label]="'Пріоритет' | t" class="px-4 py-3 text-foreground tabular-nums" data-testid="job-priority">{{ job.priority ?? '—' }}</td>
                    <td role="cell" [attr.data-label]="'Прогрес' | t" class="px-4 py-3 min-w-[120px]" data-testid="job-progress">
                      @if (stageProgress(job); as progress) {
                        <div class="flex items-center gap-2 text-xs">
                          <div role="progressbar" [attr.aria-label]="'Етапи виконання' | t"
                               [attr.aria-valuenow]="progress.done" [attr.aria-valuemax]="progress.total"
                               class="h-2 flex-1 rounded-full bg-muted overflow-hidden">
                            <div class="h-full rounded-full bg-primary" [style.width.%]="progress.percent"></div>
                          </div>
                          <span class="tabular-nums text-muted-foreground">{{ progress.done }}/{{ progress.total }}</span>
                        </div>
                      } @else {
                        <span class="text-xs text-muted-foreground">—</span>
                      }
                    </td>
                    <td role="cell" [attr.data-label]="'Статус' | t" class="px-4 py-3">
                      <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
                        [class.bg-accent]="isActive(job.status)"
                        [class.text-primary]="isActive(job.status)"
                        [class.bg-muted]="!isActive(job.status)"
                        [class.text-muted-foreground]="!isActive(job.status)">
                        {{ (jobStatusLabel(job.status)) | t }}
                      </span>
                    </td>
                    <td role="cell" [attr.data-label]="'Створено' | t" class="px-4 py-3">{{ job.created_at | vertepDate }}</td>
                    <td role="cell" [attr.data-label]="'Дії' | t" class="px-4 py-3">
                      <button (click)="openJob(job.job_id)" class="text-primary hover:text-primary text-sm font-medium mr-2">{{ 'Відкрити' | t }}</button>
                      <button (click)="editJob(job.job_id)" [disabled]="!policy.can('update_job').allowed" [title]="(policy.disabledReason('update_job') || 'Редагувати') | t" data-testid="list-edit-job" class="text-primary hover:text-blue-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Редагувати' | t }}</button>
                      @if (allowed('pause', job.status)) {
                        <button (click)="runJobAction(job.job_id, 'pause')" [disabled]="!policy.can('pause_job', job.brand_id).allowed" [title]="(policy.disabledReason('pause_job', job.brand_id) || 'Пауза') | t" data-testid="list-pause-job" class="text-primary hover:text-amber-700 text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Пауза' | t }}</button>
                      }
                      @if (allowed('resume', job.status)) {
                        <button (click)="runJobAction(job.job_id, 'resume')" [disabled]="!policy.can('resume_job', job.brand_id).allowed" [title]="(policy.disabledReason('resume_job', job.brand_id) || 'Продовжити') | t" data-testid="list-resume-job" class="text-primary hover:text-primary text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Продовжити' | t }}</button>
                      }
                      @if (allowed('retry', job.status)) {
                        <button (click)="restartJob(job)" [disabled]="restartingJobId() !== null || !policy.can('retry_job', job.brand_id).allowed" [title]="(policy.disabledReason('retry_job', job.brand_id) || 'Перезапустити') | t" data-testid="list-restart-job" class="text-primary hover:text-primary text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Перезапустити' | t }}</button>
                      }
                      @if (allowed('cancel', job.status)) {
                        <button (click)="cancelJob(job.job_id)" [disabled]="!policy.can('cancel_job', job.brand_id).allowed" [title]="(policy.disabledReason('cancel_job', job.brand_id) || 'Скасувати') | t" data-testid="list-cancel-job" class="text-muted-foreground hover:text-foreground text-sm font-medium mr-2 disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Скасувати' | t }}</button>
                      }
                      <button (click)="deleteJob(job.job_id)" [disabled]="!canDeleteJob" [title]="(deleteJobReason || 'Видалити' || '') | t" class="text-destructive hover:text-red-700 text-sm font-medium disabled:opacity-40 disabled:cursor-not-allowed">{{ 'Видалити' | t }}</button>
                    </td>
                  </tr>
                } @empty {
                  <tr role="row"><td role="cell" colspan="7" class="px-4 py-6 text-center text-muted-foreground" data-testid="jobs-empty">{{ 'Завдань не знайдено' | t }}</td></tr>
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
    </div>

    <!-- Create Job Modal -->
    <div *ngIf="showCreateModal" data-testid="create-job-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div role="dialog" aria-modal="true" aria-labelledby="create-job-title" class="bg-card rounded-xl border border-border p-4 sm:p-6 w-full max-w-3xl mx-3 max-h-[90dvh] flex flex-col min-w-0">
        <h3 id="create-job-title" class="text-lg font-semibold text-foreground mb-4">{{ 'Нове завдання' | t }}</h3>
        <ol class="mb-4 flex flex-wrap gap-2 text-xs" data-testid="job-create-steps">
          @for (step of createSteps; track step) {
            <li class="rounded-full px-3 py-1" [attr.aria-current]="createStep === $index ? 'step' : null"
                [class]="createStep === $index ? 'bg-primary text-primary-foreground' : 'bg-muted text-muted-foreground'">{{ $index + 1 }}. {{ step | t }}</li>
          }
        </ol>
        <div class="space-y-4 overflow-y-auto min-h-0 px-1">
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
          <fieldset *ngIf="createStep === 0" class="rounded-xl border border-border p-3 space-y-3">
            <legend class="px-2 text-sm font-semibold">01 · {{ 'Контент' | t }}</legend>
          <div>
            <label class="block text-sm font-medium text-foreground mb-1">{{ 'Тема' | t }}</label>
            <input [(ngModel)]="newJob.topic" data-testid="job-topic-input" placeholder="{{ 'Наприклад, Історія про діда Самогонщика' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Персонаж' | t }}</label>
              <select [(ngModel)]="newJob.character_id" data-testid="job-character-select" [disabled]="!charactersState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="">{{ 'За замовчуванням' | t }}</option>
                @for (character of characters(); track character.id) {
                  <option [value]="character.id">{{ character.name }} ({{ character.id }})</option>
                }
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Бренд' | t }}</label>
              <select [(ngModel)]="newJob.brand_id" data-testid="job-brand-select" [disabled]="!brandsState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="">{{ 'За замовчуванням' | t }}</option>
                @for (brand of brands(); track brand.id) {
                  <option [value]="brand.id">{{ brand.name }} ({{ brand.id }})</option>
                }
              </select>
            </div>
          </div>

          </fieldset>
          <fieldset *ngIf="createStep === 1" class="rounded-xl border border-border p-3 space-y-3">
            <legend class="px-2 text-sm font-semibold">02 · {{ 'Workflow та параметри' | t }}</legend>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Пріоритет (1-10)' | t }}</label>
              <input type="number" [(ngModel)]="newJob.priority" min="1" max="10" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
            </div>
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Тип завдання' | t }}</label>
              <select [(ngModel)]="newJob.task_type" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="image">{{ 'Зображення' | t }}</option>
                <option value="video">{{ 'Відео' | t }}</option>
              </select>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">Workflow</label>
              <select [(ngModel)]="newJob.workflow" data-testid="job-workflow-select" [disabled]="!workflowsState.ready()" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="">{{ 'Без workflow' | t }}</option>
                @for (workflow of workflows(); track workflow.kind + '/' + workflow.name) {
                  <option [value]="'workflows/' + workflow.kind + '/' + workflow.name">{{ workflow.kind }}/{{ workflow.name }}</option>
                }
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Співвідношення сторін' | t }}</label>
              <select [(ngModel)]="newJob.aspect_ratio" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="16:9">16:9</option>
                <option value="9:16">9:16</option>
              </select>
            </div>
          </div>

          </fieldset>
          <fieldset *ngIf="createStep === 2" class="rounded-xl border border-border p-3 space-y-3">
            <legend class="px-2 text-sm font-semibold">03 · {{ 'Вихід та планування' | t }}</legend>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Вихідний preset' | t }}</label>
              <select [(ngModel)]="newJob.output_preset" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
                <option value="youtube">YouTube</option>
                <option value="tiktok">TikTok</option>
                <option value="instagram">Instagram</option>
                <option value="facebook">Facebook</option>
              </select>
            </div>
            <div class="flex items-center gap-2">
              <input type="checkbox" [(ngModel)]="newJobScheduled" id="scheduled">
              <label for="scheduled" class="text-sm text-foreground">{{ 'Запланувати' | t }}</label>
            </div>
          </div>

          <div *ngIf="newJobScheduled">
            <label class="block text-sm font-medium text-foreground mb-1">{{ 'Дата та час' | t }}</label>
            <input type="datetime-local" [(ngModel)]="newJobDate" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
          </div>
          </fieldset>
          <dl *ngIf="createStep === 3" class="rounded-xl border border-border p-3 text-sm divide-y divide-border" data-testid="job-create-summary">
            @for (row of createSummary(); track row.label) {
              <div class="flex justify-between gap-4 py-2"><dt class="text-muted-foreground">{{ row.label | t }}</dt><dd class="min-w-0 text-right break-words">{{ row.value | t }}</dd></div>
            }
          </dl>
        </div>
        <div class="flex flex-wrap justify-end gap-2 mt-4 border-t border-border pt-3">
          <button (click)="showCreateModal = false" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Скасувати' | t }}</button>
          @if (createStep > 0) {
            <button (click)="createStep = createStep - 1" [disabled]="creating" data-testid="job-create-back" class="px-4 py-2 border border-border rounded-lg text-sm font-medium disabled:opacity-50">{{ 'Назад' | t }}</button>
          }
          @if (createStep < 3) {
            <button (click)="createStep = createStep + 1" data-testid="job-create-next" [disabled]="!canGoNext" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">{{ 'Далі' | t }}</button>
          } @else {
            <button (click)="createJob()" data-testid="job-create-submit" [disabled]="creating || !jobResourcesReady()" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">{{ (creating ? 'Створення...' : 'Створити') | t }}</button>
          }
        </div>
      </div>
    </div>
  `,
})
export class McJobsComponent implements OnInit, OnDestroy {
  readonly jobsState = new RemoteState<JobPage | undefined>(undefined);
  readonly pagedJobs = computed(() => this.jobsState.data()?.items ?? []);
  readonly total = computed(() => this.jobsState.data()?.total ?? 0);
  readonly pages = computed(() => Math.max(1, this.jobsState.data()?.pages ?? 1));
  readonly pageStatistics = computed(() => computeJobStatistics(this.pagedJobs()));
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
  createStep = 0;
  readonly createSteps = ['Контент', 'Workflow та параметри', 'Вихід та планування', 'Підсумок'];

  get canGoNext(): boolean {
    if (!this.jobResourcesReady()) return false;
    return this.createStep === 0 ? !!this.newJob.topic?.trim() : this.createStep !== 2 || !this.newJobScheduled || !!this.newJobDate;
  }

  /** What will be sent, in the words the form uses. */
  createSummary(): { label: string; value: string }[] {
    const name = (items: { id: string; name: string }[], id?: string) => items.find(item => item.id === id)?.name ?? 'За замовчуванням';
    return [
      { label: 'Тема', value: this.newJob.topic ?? '' },
      { label: 'Персонаж', value: name(this.characters(), this.newJob.character_id) },
      { label: 'Бренд', value: name(this.brands(), this.newJob.brand_id) },
      { label: 'Пріоритет', value: String(this.newJob.priority || 5) },
      { label: 'Тип завдання', value: this.newJob.task_type === 'video' ? 'Відео' : 'Зображення' },
      { label: 'Workflow', value: this.newJob.workflow?.replace(/^workflows\//, '') || 'Без workflow' },
      { label: 'Співвідношення сторін', value: this.newJob.aspect_ratio ?? '' },
      { label: 'Вихідний preset', value: this.newJob.output_preset ?? '' },
      { label: 'Дата та час', value: this.newJobScheduled ? this.newJobDate.replace('T', ' ') : 'Одразу' },
    ];
  }

  statusGroup = '';

  readonly restartingJobId = signal<string | null>(null);
  private readonly routeSubscriptions = new Subscription();

  constructor(private jobsApi: JobsApiService, private resources: ResourcesApiService, private toast: ToastService, private confirm: ConfirmService, private router: Router, private route: ActivatedRoute, public policy: PolicyService) {}

  get canCreateJob(): boolean { return this.policy.can('create_job').allowed; }
  get createJobReason(): string | null { return this.policy.disabledReason('create_job'); }
  get canDeleteJob(): boolean { return this.policy.can('delete_job').allowed; }
  get deleteJobReason(): string | null { return this.policy.disabledReason('delete_job'); }

  ngOnInit(): void {
    this.routeSubscriptions.add(this.route.queryParamMap.subscribe(params => {
      const group = params.get('group') || '';
      if (this.statusGroup !== group) this.page = 1;
      this.statusGroup = group;
      if (params.get('create') === '1' && this.canCreateJob && !this.showCreateModal) {
        this.openCreateModal();
      }
      this.loadJobs();
    }));
    this.loadCharacters();
    this.loadBrands();
    this.loadWorkflows();
  }

  ngOnDestroy(): void {
    this.routeSubscriptions.unsubscribe();
    this.jobsState.reset();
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
    const query = { statusGroup: this.statusGroup || undefined, search: this.search || undefined, page: this.page, perPage: this.pageSize };
    this.jobsState.run(() => this.jobsApi.listPage(query).pipe(map(result => {
      // The API is paginated; accept older plain array replies without issuing a second request.
      if (Array.isArray(result)) return { items: result, total: result.length, page: query.page, per_page: query.perPage,
        pages: Math.max(1, Math.ceil(result.length / query.perPage)), has_more: result.length > query.perPage };
      return { ...result, items: result.items || [] };
    })), 'Не вдалося завантажити завдання');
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

  isActive(status: string): boolean {
    return inStatusGroup(status, 'active');
  }

  stageProgress(job: Job): { done: number; total: number; percent: number } | null {
    const stages = Object.values(job.stages || {});
    if (!stages.length) return null;
    const done = stages.filter(stage => stage.status === 'READY').length;
    return { done, total: stages.length, percent: Math.round(done / stages.length * 100) };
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
    this.createStep = 0;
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
        this.creating = false;
        this.loadJobs();
        this.toast.show('Завдання створено', 'success');
      },
      error: (err) => {
        this.creating = false;
        this.toast.show(err.message || 'Помилка створення', 'error');
      },
    });
  }

  openJob(id: string): void {
    this.router.navigate(['/mc/jobs', id]);
  }

  allowed(action: string, status: string): boolean { return jobActionAllowed(action, status); }

  editJob(id: string): void {
    this.router.navigate(['/mc/jobs', id], { queryParams: { edit: '1' } });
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
