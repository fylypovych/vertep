import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { I18nService } from '../../core/i18n/i18n.service';
import { ChangeDetectorRef, Component, inject, OnInit } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { HttpClient, HttpContext } from '@angular/common/http';
import { ResourcesApiService } from '../../core/api/resources.api';
import { BACKGROUND_REQUEST } from '../../core/interceptors/auth.interceptor';
import { CommonModule } from '@angular/common';
import { Router, RouterModule } from '@angular/router';
import { SystemApiService } from '../../core/api/system.api';
import { WorkersApiService } from '../../core/api/workers.api';
import { JobsApiService } from '../../core/api/jobs.api';
import { OperationsApiService } from '../../core/api/operations.api';
import { PolicyService } from '../../core/services/policy.service';
import { Alert, Worker, Job } from '../../core/models';
import { nodePlacementLabel, computeJobStatistics, inStatusGroup, statusLabel, workerStatusLabel } from '../../core/presentation';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { RemoteState } from '../../core/state/remote-state';
import { serviceChecks } from '../../health/health.presentation';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';

const ONLINE: string[] = ['READY', 'BUSY', 'ONLINE', 'FREE', 'SELF_TESTING'];

function gigabytes(bytes: number, locale: string): string {
  const value = bytes / 1024 ** 3;
  const digits = value < 10 ? 1 : 0;
  return `${value.toLocaleString(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits })} GB`;
}

function usedOfBytes(locale: string, used?: number, total?: number): string | null {
  return used == null || !total ? null : `${gigabytes(used, locale)} | ${gigabytes(total, locale)}`;
}

function usedOfCores(used?: number, total?: number): string | null {
  return used == null || !total ? null : `${used} | ${total} CPU`;
}

interface ResourceRow {
  label: string;
  value: number | null;
  colorClass: string;
  detail: string | null;
}

interface ArchitectureItem {
  placement: string;
  label: string;
  count: number;
  capabilities: string[];
}

interface StatusCounts {
  inProgress: number | null;
  queued: number | null;
  completed: number | null;
  failed: number | null;
  paused: number | null;
  cancelled: number | null;
  waiting: number | null;
}
interface UpcomingPublication { id: string; brand: string; text?: string; filename: string; scheduled_at: string; channels: string; }

@Component({
  selector: 'app-mc-dashboard',
  standalone: true,
  imports: [TPipe, CommonModule, RouterModule, LoadingStateComponent, ErrorStateComponent, VertepDatePipe],
  template: `
    <div class="dashboard-content" data-testid="dashboard">
      <header class="flex flex-wrap items-center justify-between gap-2">
        <h1 class="text-xl sm:text-2xl font-semibold text-foreground">{{ 'Головна панель' | t }}</h1>
        @if (canCreateJob) {
          <a [routerLink]="jobsPath" [queryParams]="{ create: '1' }" data-testid="dashboard-create-job"
             class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium focus-visible:ring-2 focus-visible:ring-primary">
            {{ 'Нове завдання' | t }}
          </a>
        }
      </header>
      @if (dashboardState.loading() && !dashboardState.ready()) {
        <app-loading-state />
      } @else if (dashboardState.failed()) {
        <app-error-state [message]="dashboardState.error()!" (retry)="loadData()" />
      } @else {
        <!-- Metric Cards -->
        <div class="dashboard-metrics grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <div class="dashboard-metric dashboard-metric-success bg-card rounded-xl border border-border p-4" data-testid="stat-workers">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Воркери' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(onlineWorkers) }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'У мережі' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 dashboard-metric-icon-bg-success rounded-lg flex items-center justify-center">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z"/></svg>
              </div>
            </div>
          </div>
          <a [routerLink]="jobsPath" [queryParams]="{group:'active'}" aria-label="{{ 'Відкрити активні завдання' | t }}" class="block dashboard-metric dashboard-metric-info bg-card rounded-xl border border-border p-4 hover:border-primary transition-colors" data-testid="stat-active-jobs">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Активні завдання' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(activeJobs) }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'В процесі' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 dashboard-metric-icon-bg-info rounded-lg flex items-center justify-center">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z"/></svg>
              </div>
            </div>
          </a>
          <a [routerLink]="jobsPath" [queryParams]="{group:'queued'}" aria-label="{{ 'Відкрити завдання у черзі' | t }}" class="block dashboard-metric dashboard-metric-warning bg-card rounded-xl border border-border p-4 hover:border-primary transition-colors" data-testid="stat-queued-jobs">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Завдань у черзі' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(queuedJobs) }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'Очікують' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 dashboard-metric-icon-bg-warning rounded-lg flex items-center justify-center">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
              </div>
            </div>
          </a>
          <div class="dashboard-metric dashboard-metric-destructive bg-card rounded-xl border border-border p-4" data-testid="stat-system-state">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Стан системи' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ systemStateLabel | t }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ displaySystemReason | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 dashboard-metric-icon-bg-destructive rounded-lg flex items-center justify-center">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
              </div>
            </div>
          </div>
        </div>


        <!-- The central production overview uses the authenticated jobs response, never demo data. -->
        <div class="grid grid-cols-1 xl:grid-cols-12 gap-4 min-w-0" data-testid="dashboard-production">
          <section class="bg-card rounded-xl border border-border p-4 min-w-0 xl:col-span-7">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 class="text-base font-semibold">{{ 'Активні завдання' | t }}</h2>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'active'}" class="text-sm text-primary hover:underline">{{ 'Усі завдання' | t }}</a>
            </div>
            @if (jobsState.loading()) {
              <app-loading-state />
            } @else if (jobsState.failed()) {
              <app-error-state [message]="jobsState.error()!" (retry)="loadJobs()" />
            } @else {
              <div class="space-y-2">
                @for (job of productionJobs; track job.job_id) {
                  <a [routerLink]="[jobsPath, job.job_id]" class="block rounded-lg border border-border p-3 hover:border-primary focus-visible:ring-2 focus-visible:ring-primary">
                    <div class="flex flex-wrap items-start justify-between gap-2">
                      <div class="min-w-0">
                        <p class="font-medium break-words">{{ job.topic || job.job_id }}</p>
                        <p class="text-xs text-muted-foreground break-words">{{ job.job_id }} · {{ job.brand_id }}</p>
                      </div>
                      <span class="rounded-md bg-muted text-xs text-foreground px-2 py-1">{{ jobStatus(job) | t }}</span>
                    </div>
                    @if (stageProgress(job); as progress) {
                      <div class="mt-3 flex items-center justify-between gap-2 text-xs">
                        <span class="text-muted-foreground">{{ 'Етапи виконання' | t }}</span>
                        <span>{{ progress.done }}/{{ progress.total }}</span>
                      </div>
                      <div role="progressbar" [attr.aria-label]="'Етапи виконання' | t"
                           [attr.aria-valuenow]="progress.done" [attr.aria-valuemax]="progress.total"
                           class="mt-1 h-2 rounded-full bg-muted overflow-hidden">
                        <div class="h-full rounded-full bg-primary" [style.width.%]="progress.percent"></div>
                      </div>
                    }
                  </a>
                } @empty {
                  <p class="text-sm text-muted-foreground py-3">{{ 'Завдань не знайдено' | t }}</p>
                }
              </div>
            }
          </section>
          <section class="bg-card rounded-xl border border-border p-4 min-w-0 xl:col-span-5">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 class="text-base font-semibold">{{ 'На погодженні' | t }}</h2>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'waiting'}" class="text-sm text-primary hover:underline">{{ 'Переглянути' | t }}</a>
            </div>
            @if (jobsState.ready()) {
              @for (job of approvalJobs; track job.job_id) {
                <a class="flex flex-wrap justify-between gap-2 border-b border-border py-3 last:border-0 hover:text-primary" [routerLink]="[jobsPath, job.job_id]">
                  <div class="min-w-0">
                    <p class="font-medium break-words">{{ job.topic || job.job_id }}</p>
                    <p class="text-xs text-muted-foreground">{{ jobStatus(job) | t }}</p>
                  </div>
                </a>
              } @empty {
                <p class="text-sm text-muted-foreground py-3">{{ 'Немає даних' | t }}</p>
              }
            } @else {
              <p class="text-sm text-muted-foreground">{{ 'Немає даних' | t }}</p>
            }
          </section>
        </div>

        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 min-w-0">
          <section class="bg-card rounded-xl border border-border p-4 min-w-0" data-testid="dashboard-scheduled-jobs">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 class="text-base font-semibold">{{ 'Заплановані завдання' | t }}</h2>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'queued'}" class="text-sm text-primary hover:underline">{{ 'Завдання' | t }}</a>
            </div>
            @for (job of scheduledJobs; track job.job_id) {
              <a [routerLink]="[jobsPath, job.job_id]" class="block border-b border-border py-3 last:border-0 hover:text-primary">
                <p class="font-medium break-words">{{ job.topic || job.job_id }}</p>
                <time class="text-xs text-muted-foreground" [attr.datetime]="job.scheduled_for">{{ job.scheduled_for | vertepDate }}</time>
              </a>
            } @empty {
              <p class="text-sm text-muted-foreground">{{ 'Немає даних' | t }}</p>
            }
          </section>
          <section class="bg-card rounded-xl border border-border p-4 min-w-0" data-testid="dashboard-recent-artifacts">
            <h2 class="text-base font-semibold mb-3">{{ 'Останні матеріали' | t }}</h2>
            @for (entry of recentArtifacts; track entry.job.job_id + '/' + entry.artifact.artifact_id) {
              <a [routerLink]="[jobsPath, entry.job.job_id]" class="block border-b border-border py-3 last:border-0 hover:text-primary">
                <p class="font-medium break-words">{{ entry.artifact.filename || entry.artifact.name }}</p>
                <p class="text-xs text-muted-foreground">{{ entry.job.topic || entry.job.job_id }}</p>
              </a>
            } @empty {
              <p class="text-sm text-muted-foreground">{{ 'Немає даних' | t }}</p>
            }
          </section>
        </div>

        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 min-w-0">
          <section class="bg-card rounded-xl border border-border p-4 min-w-0" data-testid="dashboard-publications">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 class="text-base font-semibold">{{ 'Найближчі публікації' | t }}</h2>
              <a [routerLink]="publishedPath" class="text-sm text-primary hover:underline">{{ 'Опубліковане' | t }}</a>
            </div>
            @for (post of publications; track post.brand + post.id) {
              <div class="border-b border-border py-3 last:border-0">
                <p class="font-medium break-words">{{ post.text || post.filename }}</p>
                <p class="text-xs text-muted-foreground"><time [attr.datetime]="post.scheduled_at">{{ post.scheduled_at | vertepDate }}</time> · {{ post.brand }}{{ post.channels ? ' · ' + post.channels : '' }}</p>
              </div>
            } @empty {
              <p class="text-sm text-muted-foreground">{{ (publications ? 'Запланованих публікацій немає' : 'Немає даних') | t }}</p>
            }
          </section>
          <section class="bg-card rounded-xl border border-border p-4 min-w-0" data-testid="dashboard-workers">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
              <h2 class="text-base font-semibold">{{ 'Стан воркерів' | t }}</h2>
              <a [routerLink]="workersPath" class="text-sm text-primary hover:underline">{{ 'Усі вузли' | t }}</a>
            </div>
            @for (worker of workers; track worker.node_id || worker.node_name) {
              <div class="flex flex-wrap items-center justify-between gap-2 border-b border-border py-3 last:border-0">
                <div class="min-w-0">
                  <p class="font-medium break-words">{{ worker.node_name }}</p>
                  @if (worker.current_job) { <p class="text-xs text-muted-foreground">{{ worker.current_job }}</p> }
                </div>
                <span class="rounded-md bg-muted px-2 py-1 text-xs" [class.text-success]="isOnline(worker)" [class.text-destructive]="!isOnline(worker)">{{ workerStatus(worker) | t }}</span>
              </div>
            } @empty {
              <p class="text-sm text-muted-foreground">{{ 'Немає підключених вузлів' | t }}</p>
            }
          </section>
        </div>

        <section class="bg-card rounded-xl border border-border p-4 min-w-0" data-testid="dashboard-critical-alerts">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h2 class="text-base font-semibold">{{ 'Критичні алерти' | t }}</h2>
            <a [routerLink]="alertsPath" class="text-sm text-primary hover:underline">{{ 'Усі алерти' | t }}</a>
          </div>
          @for (alert of criticalAlerts; track alert.id || (alert.type + '-' + alert.created_at)) {
            <a [routerLink]="alertsPath" class="flex flex-wrap items-start justify-between gap-2 border-b border-border py-3 last:border-0 hover:text-primary">
              <div class="min-w-0">
                <p class="font-medium break-words">{{ alert.message || alert.type }}</p>
                <p class="text-xs text-muted-foreground">{{ alert.node_name || alert.job_id || alert.type }}</p>
              </div>
              <span class="rounded-md bg-void-crimson/10 text-void-crimson text-xs px-2 py-1">{{ alert.severity }}</span>
            </a>
          } @empty {
            <p class="text-sm text-muted-foreground">{{ 'Немає критичних алертів' | t }}</p>
          }
        </section>

        <!-- Architecture & Job Status Panels -->
        <div class="dashboard-panels grid grid-cols-1 xl:grid-cols-12">
          <div class="bg-card rounded-xl border border-border p-4 xl:col-span-6">
            <h3 class="text-sm font-semibold text-foreground mb-3">{{ 'Архітектура системи' | t }}</h3>
            <div class="space-y-2" data-testid="architecture">
              <div class="flex items-center gap-2">
                <span class="px-3 py-1.5 bg-primary text-primary-foreground rounded-lg font-semibold text-sm">{{ 'CORE' }}</span>
                <span class="text-sm text-muted-foreground">{{ coreModules.join(' / ') || 'Base' }}</span>
              </div>
              @if (architectureItems.length > 0) {
                <div class="ml-4 space-y-1 border-l-2 border-border pl-4">
                  @for (item of architectureItems; track item.placement) {
                    <div class="flex items-center text-sm gap-2">
                      <span class="w-2 h-2 rounded-full bg-void-mint flex-shrink-0"></span>
                      <span class="text-foreground min-w-0 truncate">{{ (item.label) | t }}</span>
                      @if (item.capabilities.length > 0) {
                        <span class="text-xs text-muted-foreground flex-shrink-0">({{ item.capabilities.slice(0, 3).join(', ') }}{{ item.capabilities.length > 3 ? '…' : '' }})</span>
                      }
                      <span class="ml-auto text-void-cyan font-medium">{{ item.count }}</span>
                    </div>
                  }
                </div>
              } @else {
                <p class="text-sm text-muted-foreground ml-4">{{ 'Немає підключених вузлів' | t }}</p>
              }
            </div>
          </div>
          <div class="bg-card rounded-xl border border-border p-4 xl:col-span-6">
            <h3 class="text-sm font-semibold text-foreground mb-3">{{ 'Статуси завдань' | t }}</h3>
            <div class="grid grid-cols-2 gap-4" data-testid="job-statuses">
              <a [routerLink]="jobsPath" [queryParams]="{group: 'active'}" class="text-center p-3 rounded-lg bg-void-cyan/10 hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-active">
                <div class="text-3xl font-bold text-void-cyan">{{ metric(statusCounts.inProgress) }}</div>
                <div class="text-sm text-muted-foreground">{{ 'В процесі' | t }}</div>
              </a>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'queued'}" class="text-center p-3 rounded-lg bg-void-amber/10 hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-queued">
                <div class="text-3xl font-bold text-void-amber">{{ metric(statusCounts.queued) }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Очікують' | t }}</div>
              </a>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'completed'}" class="text-center p-3 rounded-lg bg-void-mint/10 hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-completed">
                <div class="text-3xl font-bold text-void-mint">{{ metric(statusCounts.completed) }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Завершено' | t }}</div>
              </a>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'failed'}" class="text-center p-3 rounded-lg bg-void-crimson/10 hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-failed">
                <div class="text-3xl font-bold text-void-crimson">{{ metric(statusCounts.failed) }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Помилки' | t }}</div>
              </a>
            </div>
            <div class="grid grid-cols-3 gap-4 mt-4">
              <a [routerLink]="jobsPath" [queryParams]="{group: 'paused'}" class="text-center p-3 rounded-lg bg-muted hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-paused">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts.paused) }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Призупинено' | t }}</div>
              </a>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'cancelled'}" class="text-center p-3 rounded-lg bg-muted hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-cancelled">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts.cancelled) }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Скасовано' | t }}</div>
              </a>
              <a [routerLink]="jobsPath" [queryParams]="{group: 'waiting'}" class="text-center p-3 rounded-lg bg-muted hover:ring-1 hover:ring-primary focus-visible:ring-2 focus-visible:ring-primary" data-testid="job-status-waiting">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts.waiting) }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Очікують систему' | t }}</div>
              </a>
            </div>
          </div>
        </div>

        <!-- Resources Panel -->
        <div class="bg-card rounded-xl border border-border p-4" data-testid="resources">
          <h3 class="text-sm font-semibold text-foreground mb-3">{{ 'Ресурси системи' | t }}</h3>
          @if (resourceRowsComputed.length > 0) {
            <div class="space-y-4">
              @for (resource of resourceRowsComputed; track resource.label) {
                <div>
                  <div class="flex justify-between text-sm mb-1">
                    <span class="text-muted-foreground">{{ (resource.label) | t }}</span>
                    <span class="text-foreground font-medium">
                      {{ resource.value == null ? ('Немає даних' | t) : resource.value + '%' }}
                      @if (resource.value != null && resource.detail) {
                        <span class="text-muted-foreground font-normal" [attr.data-testid]="'resource-detail-' + resource.label"> ({{ resource.detail }})</span>
                      }
                    </span>
                  </div>
                  <div class="mc-dashboard-resource-track w-full rounded-full h-2 overflow-hidden" [ngClass]="resource.colorClass">
                    @if (resource.value != null) {
                      <div class="h-full rounded-full" [style.width.%]="resource.value"></div>
                    }
                  </div>
                </div>
              }
            </div>
          } @else {
            <div class="text-center py-6 text-muted-foreground" data-testid="resources-empty">
              <svg class="w-8 h-8 mx-auto mb-2 text-muted-foreground" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z"/></svg>
              <p class="text-sm">{{ 'Немає даних про ресурси' | t }}</p>
              <p class="text-xs text-muted-foreground mt-1">{{ 'Дані з\\'являться після підключення вузлів' | t }}</p>
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class McDashboardComponent implements OnInit {
  dashboardState = new RemoteState<any>({});
  onlineWorkers: number | null = null;
  get activeJobs(): number | null { return this.jobsState.ready() ? computeJobStatistics(this.jobsState.data()).active : null; }
  get queuedJobs(): number | null { return this.jobsState.ready() ? computeJobStatistics(this.jobsState.data()).queued : null; }
  systemState = 'NORMAL';
  systemReason = 'Штатний режим';
  private healthProblem = false;
  private missingComfyuiCheckpoint = false;
  get displaySystemReason(): string {
    return this.systemState === 'NORMAL' && this.healthProblem
      ? this.missingComfyuiCheckpoint ? 'Потрібна модель зображень для ComfyUI' : 'Відкрити системні перевірки'
      : this.systemReason;
  }
  coreModules: string[] = [];
  architectureItems: ArchitectureItem[] = [];
  get statusCounts(): StatusCounts {
    if (!this.jobsState.ready()) return { inProgress: null, queued: null, completed: null, failed: null, paused: null, cancelled: null, waiting: null };
    const stats = computeJobStatistics(this.jobsState.data());
    return { inProgress: stats.active, queued: stats.queued, completed: stats.completed, failed: stats.failed, paused: stats.paused, cancelled: stats.cancelled, waiting: stats.waiting };
  }
  resources: { label: string; value: number | null; color: string; detail: string | null }[] = [];
  workers: Worker[] = [];
  alerts: Alert[] = [];
  /** null until the plan has been read: an unavailable Publisher is not an empty plan. */
  publications: UpcomingPublication[] | null = null;

  private readonly router = inject(Router);
  private readonly i18n: I18nService = inject(I18nService);
  private readonly systemApi: SystemApiService = inject(SystemApiService);
  private readonly workersApi: WorkersApiService = inject(WorkersApiService);
  private readonly jobsApi: JobsApiService = inject(JobsApiService);
  private readonly operationsApi: OperationsApiService = inject(OperationsApiService);
  private readonly resourcesApi = inject(ResourcesApiService);
  private readonly http = inject(HttpClient);
  private readonly policy: PolicyService = inject(PolicyService);
  private readonly cdr = inject(ChangeDetectorRef);
  readonly jobsState = new RemoteState<Job[]>([]);

  protected get jobsPath(): string {
    return panelRoutePrefix(this.router.url) + '/jobs';
  }

  protected get alertsPath(): string {
    return panelRoutePrefix(this.router.url) + '/alerts';
  }

  protected get workersPath(): string { return panelRoutePrefix(this.router.url) + '/workers'; }
  protected get publishedPath(): string { return panelRoutePrefix(this.router.url) + '/published'; }
  protected isOnline(worker: Worker): boolean { return ONLINE.includes(worker.status); }
  protected workerStatus(worker: Worker): string { return workerStatusLabel(worker.status); }

  /** Photo posts are planned per brand; a brand whose plan cannot be read is left out. */
  private async loadPublications(): Promise<void> {
    type Plan = { items: { id: string; text?: string; filename: string; state: string; scheduled_at?: string; channels?: { platform: string }[] }[] };
    try {
      const brands = await firstValueFrom(this.resourcesApi.brands());
      const plans = await Promise.allSettled(brands.map(async brand => {
        const plan = await firstValueFrom(this.http.get<Plan>('/api/publisher/photo-posts', {
          params: { brand_id: brand.id }, context: new HttpContext().set(BACKGROUND_REQUEST, true) }));
        return plan.items.filter(post => post.state === 'scheduled' && Date.parse(post.scheduled_at ?? '') > Date.now())
          .map(post => ({ ...post, scheduled_at: post.scheduled_at!, brand: brand.name,
            channels: [...new Set((post.channels ?? []).map(channel => channel.platform))].join(', ') }));
      }));
      const read = plans.flatMap(plan => plan.status === 'fulfilled' ? [plan.value] : []);
      this.publications = read.length || !brands.length
        ? read.flat().sort((a, b) => Date.parse(a.scheduled_at) - Date.parse(b.scheduled_at)).slice(0, 4) : null;
    } catch { this.publications = null; }
    this.cdr.markForCheck();
  }

  protected get canCreateJob(): boolean {
    return this.policy.can('create_job').allowed;
  }

  get criticalAlerts(): Alert[] {
    return this.alerts
      .filter(a => ['error', 'critical'].includes(a.severity) && !a.resolved_at && a.state !== 'resolved')
      .slice(0, 4);
  }

  ngOnInit(): void {
    this.loadData();
  }

  loadData(): void {
    this.dashboardState.run(() => Promise.all([
      firstValueFrom(this.systemApi.status()).then(status => this.applySystemStatus(status)),
      firstValueFrom(this.workersApi.list()).then(workers => this.applyWorkers(workers)),
    ]), 'Не вдалося завантажити панель');
    this.loadJobs();
    void this.loadPublications();
    this.operationsApi.alerts().subscribe({
      next: alerts => {
        this.alerts = Array.isArray(alerts) ? alerts : [];
        this.cdr.markForCheck();
      },
      error: () => {
        this.alerts = [];
        this.cdr.markForCheck();
      },
    });
    this.systemApi.health().subscribe({
      next: report => {
        this.healthProblem = report.status === 'UNHEALTHY';
        const failures = serviceChecks(report.checks || {}).filter(check => check.required !== false && check.value[0] === false);
        this.missingComfyuiCheckpoint = failures.length === 1 && failures[0].value[1] === 'health_gpu_model_missing';
        this.cdr.markForCheck();
      },
      error: () => {},
    });
  }

  private applySystemStatus(status: any): void {
        this.systemState = status.system?.state || 'NORMAL';
        this.systemReason = status.system?.reason || 'Штатний режим';
        if (status.providers) {
          const modules: string[] = [];
          const providers = status.providers as Record<string, { configured?: boolean }>;
          if (providers['llm']?.configured) modules.push('LLM');
          if (providers['tts']?.configured) modules.push('TTS');
          if (providers['compute']?.configured) modules.push('GPU');
          if (providers['assembly']?.configured) modules.push('FFmpeg');
          if (status.telegram) modules.push('Telegram');
          this.coreModules = modules;
        }
        if (status.resources && (status.resources.cpu !== undefined || status.resources.ram !== undefined || status.resources.disk !== undefined)) {
          this.resources = [
            { label: 'CPU', value: status.resources.cpu ?? null, color: 'progress-void-cyan', detail: usedOfCores(status.resources.cpu_used_cores, status.resources.cpu_cores) },
            { label: 'RAM', value: status.resources.ram ?? null, color: 'progress-void-mint', detail: usedOfBytes(this.i18n.locale, status.resources.ram_used_bytes, status.resources.ram_total_bytes) },
            { label: 'Диск', value: status.resources.disk ?? null, color: 'progress-void-amber', detail: usedOfBytes(this.i18n.locale, status.resources.disk_used_bytes, status.resources.disk_total_bytes) },
          ];
        }
        this.cdr.markForCheck();
  }

  private applyWorkers(workers: Worker[]): void {
        this.workers = workers;
        this.onlineWorkers = workers.filter((w: any) => ONLINE.includes(w.status)).length;
        const groups: Record<string, { count: number; capabilities: Set<string> }> = {};
        workers.filter((w: any) => ONLINE.includes(w.status)).forEach((w: any) => {
          const placement = w.is_core_local === true ? 'core' : 'worker';
          if (!groups[placement]) {
            groups[placement] = { count: 0, capabilities: new Set() };
          }
          groups[placement].count++;
          (w.capabilities || []).forEach((c: any) => groups[placement].capabilities.add(c));
        });
        this.architectureItems = Object.entries(groups).map(([placement, data]) => ({
          placement,
          label: nodePlacementLabel(placement === 'core'),
          count: data.count,
          capabilities: Array.from(data.capabilities),
        }));
        this.cdr.markForCheck();
  }

  loadJobs(): void {
    this.jobsState.run(() => this.jobsApi.list(), 'Не вдалося завантажити завдання');
  }

  get productionJobs(): Job[] {
    return this.jobsState.data().filter(job => inStatusGroup(job.status, 'active') || inStatusGroup(job.status, 'queued') || job.status === 'TTS_GENERATING')
      .sort((a, b) => Number(inStatusGroup(b.status, 'active')) - Number(inStatusGroup(a.status, 'active')) || (b.created_at || "").localeCompare(a.created_at || "")).slice(0, 4);
  }

  get approvalJobs(): Job[] {
    return this.jobsState.data().filter(job => ['PENDING_APPROVAL', 'SCRIPT_PENDING_APPROVAL', 'STORYBOARD_PENDING_APPROVAL', 'STORYBOARD_READY', 'VIDEO_PENDING_APPROVAL'].includes(job.status))
      .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || "")).slice(0, 4);
  }

  get scheduledJobs(): Job[] {
    return (this.jobsState.ready() ? this.jobsState.data() : []).filter(job => job.scheduled_for && Date.parse(job.scheduled_for) > Date.now() && inStatusGroup(job.status, 'queued'))
      .sort((a, b) => a.scheduled_for!.localeCompare(b.scheduled_for!)).slice(0, 4);
  }

  get recentArtifacts() {
    return (this.jobsState.ready() ? this.jobsState.data() : []).flatMap(job => (job.artifacts || []).filter(artifact => artifact.valid && artifact.created_at).map(artifact => ({ job, artifact })))
      .sort((a, b) => b.artifact.created_at!.localeCompare(a.artifact.created_at!)).slice(0, 4);
  }

  jobStatus(job: Job): string { return statusLabel(job.status); }

  stageProgress(job: Job): { done: number; total: number; percent: number } | null {
    const stages = Object.values(job.stages || {});
    if (!stages.length) return null;
    const done = stages.filter(stage => stage.status === 'READY').length;
    return { done, total: stages.length, percent: Math.round(done / stages.length * 100) };
  }

  get systemStateLabel(): string {
    if (this.systemState === 'NORMAL' && this.healthProblem) return 'Система має проблеми';
    const labels: Record<string, string> = {
      'OK': 'Працює',
      'HEALTHY': 'Працює',
      'NORMAL': 'Нормальний',
      'FAILED': 'Помилка',
      'ERROR': 'Помилка',
      'OFFLINE': 'Недоступний',
      'MAINTENANCE': 'Обслуговування',
      'UPDATING': 'Оновлення',
      'EMERGENCY': 'Аварія',
    };
    return labels[this.systemState.toUpperCase()] || this.systemState;
  }

  /** Computed resource rows including GPU when available */
  get resourceRowsComputed(): ResourceRow[] {
    const base = this.resources.map(r => ({
      label: r.label,
      value: r.value,
      colorClass: r.color,
      detail: r.detail,
    }));
    const gpus = this.workers.filter(w => ONLINE.includes(w.status) && (w.vram_mb || w.gpu_name));
    if (!gpus.length) return base;
    const total = gpus.reduce((sum, w) => sum + (w.vram_mb || 0), 0);
    const used = gpus.reduce((sum, w) => sum + Math.max(0, (w.vram_mb || 0) - (w.free_vram_mb ?? w.vram_mb ?? 0)), 0);
    const loads = gpus.map(w => w.gpu_load).filter((v): v is number => v != null);
    const value = loads.length ? Math.round(loads.reduce((a, b) => a + b, 0) / loads.length) : total ? Math.round(used / total * 100) : null;
    const vram = total ? `${usedOfBytes(this.i18n.locale, used * 1024 ** 2, total * 1024 ** 2)} VRAM` : null;
    const detail = [vram, `${gpus.length} GPU`].filter(Boolean).join(' · ');
    return [...base, { label: 'GPU', value, colorClass: 'progress-void-violet', detail }];
  }

  metric(value: number | null): string { return value == null ? this.i18n.t('Немає даних') : value.toLocaleString(this.i18n.locale); }
}