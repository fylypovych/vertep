import { Component } from '@angular/core';
import { TPipe } from '../core/i18n/t.pipe';
import { CommonModule } from '@angular/common';
import { VertepDatePipe } from '../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';
import { RouterLink } from '@angular/router';
import { HealthController } from './health.controller';

@Component({
  selector: 'app-health',
  standalone: true,
  imports: [TPipe, CommonModule, RouterLink, VertepDatePipe, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="panel-page space-y-6" data-testid="health-page">
      <div class="panel-page-heading flex items-center justify-between">
        <h3 class="text-lg font-semibold text-slate-900">{{ 'Стан системи' | t }}</h3>
        @if (grafanaUrl(); as url) {
          <a [href]="url" target="_blank" rel="noopener noreferrer" class="text-sm text-emerald-600 hover:text-emerald-700 font-medium">Grafana</a>
        } @else {
          <span class="text-sm text-muted-foreground">{{ 'Посилання на Grafana недоступне' | t }}</span>
        }
      </div>

      @if (healthState.loading() && !healthState.data()) {
        <app-loading-state />
      } @else if (healthState.failed()) {
        <app-error-state [message]="healthState.error()!" (retry)="loadHealth()" />
      } @else {
        <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
          <div class="bg-slate-50 rounded-lg p-4">
            <p class="text-xs text-slate-500 mb-1">{{ 'Загальний стан' | t }}</p>
            <p class="text-sm font-medium" [class.text-emerald-600]="healthOk()" [class.text-red-600]="!healthOk()">{{ healthLabel(healthStatus()) | t }}</p>
          </div>
          <div class="bg-slate-50 rounded-lg p-4">
            <p class="text-xs text-slate-500 mb-1">{{ 'Сервіс' | t }}</p>
            <p class="text-sm font-medium text-slate-900">{{ (service() === 'core' ? 'Основний вузол' : service()) | t }}</p>
          </div>
          <div class="bg-slate-50 rounded-lg p-4">
            <p class="text-xs text-slate-500 mb-1">{{ 'Активних завдань' | t }}</p>
            <p class="text-sm font-medium text-slate-900">{{ jobsCount() }}</p>
          </div>
        </div>

        <div class="mb-6">
          <h4 class="text-sm font-medium text-slate-900 mb-2">{{ 'Перевірки' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            @for (check of checks(); track check.key) {
              <div class="flex items-center justify-between bg-slate-50 rounded-lg p-3">
                <span class="text-sm text-slate-700">{{ checkName(check.key) | t }}</span>
                <div class="flex items-center gap-2">
                  <span class="text-xs text-slate-500" [attr.title]="check.value[1]">{{ checkReason(check.value[1]) | t }}</span>
                  @if (check.value[1] === 'health_gpu_model_missing' && policy.userRole() === 'admin') {
                    <a [routerLink]="settingsPath()" [queryParams]="comfyuiQueryParams()" fragment="comfyui-checkpoint" class="text-xs text-emerald-700 hover:underline"
                       data-testid="health-comfyui-settings">{{ 'Налаштувати модель ComfyUI' | t }}</a>
                  }
                  @if (check.required === false && check.value[0] !== null) { <span class="text-xs text-slate-500">{{ 'Необов’язкова перевірка' | t }}</span> }
                  <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                        [class.bg-emerald-50]="check.value[0] === true"
                        [class.text-emerald-700]="check.value[0] === true"
                        [class.bg-red-50]="check.value[0] === false"
                        [class.text-red-700]="check.value[0] === false">
                    {{ (check.value[1] === 'health_gpu_model_missing' ? 'Потрібна модель' : checkStatus(check.value[0])) | t }}
                  </span>
                </div>
              </div>
            }
          </div>
        </div>

        <div class="mb-6">
          <h4 class="text-sm font-medium text-slate-900 mb-2">{{ 'Метрики' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            <div class="bg-slate-50 rounded-lg p-4">
              <p class="text-xs text-slate-500">{{ 'Всього завдань' | t }}</p>
              <p class="text-xl font-bold text-slate-900">{{ metrics()['jobs_total'] || 0 }}</p>
            </div>
            <div class="bg-slate-50 rounded-lg p-4">
              <p class="text-xs text-slate-500">{{ 'Готові до виконання' | t }}</p>
              <p class="text-xl font-bold text-slate-900">{{ metrics()['queue_ready'] || 0 }}</p>
            </div>
            <div class="bg-slate-50 rounded-lg p-4">
              <p class="text-xs text-slate-500">{{ 'В обробці' | t }}</p>
              <p class="text-xl font-bold text-slate-900">{{ metrics()['queue_inflight'] || 0 }}</p>
            </div>
            <div class="bg-slate-50 rounded-lg p-4">
              <p class="text-xs text-slate-500">{{ 'Воркери онлайн' | t }}</p>
              <p class="text-xl font-bold text-slate-900">{{ metrics()['workers_online'] || 0 }}</p>
            </div>
          </div>

          @if (jobsByStatus().length > 0) {
            <div class="mt-4">
              <h5 class="text-xs font-medium text-slate-500 mb-2">{{ 'Завдання за станом' | t }}</h5>
              <div class="flex flex-wrap gap-2">
                @for (item of jobsByStatus(); track item.status) {
                  <span class="px-2 py-1 rounded-full text-xs"
                        [class.bg-emerald-50]="item.count > 0 && ['READY', 'PUBLISHED'].includes(item.status)"
                        [class.text-emerald-700]="item.count > 0 && ['READY', 'PUBLISHED'].includes(item.status)"
                        [class.bg-red-50]="item.count > 0 && ['FAILED', 'CANCELLED'].includes(item.status)"
                        [class.text-red-700]="item.count > 0 && ['FAILED', 'CANCELLED'].includes(item.status)"
                        [class.bg-slate-100]="!['READY', 'PUBLISHED', 'FAILED', 'CANCELLED'].includes(item.status) || item.count === 0"
                        [class.text-slate-600]="!['READY', 'PUBLISHED', 'FAILED', 'CANCELLED'].includes(item.status) || item.count === 0">
                    {{ (item.status) | t }}: {{ item.count }}
                  </span>
                }
              </div>
            </div>
          }
        </div>

        <div>
          <h4 class="text-sm font-medium text-slate-900 mb-2">{{ 'Несправності за останню добу' | t }}</h4>
          @if (historyState.loading() && !historyState.data().length) {
            <div class="animate-pulse bg-slate-100 rounded-lg h-20"></div>
          } @else if (historyState.failed()) {
            <app-error-state [message]="historyState.error()!" (retry)="loadHistory()" />
          } @else if (historyState.data().length === 0) {
            <p class="text-sm text-slate-500">{{ 'Несправностей не зафіксовано' | t }}</p>
          } @else {
            <div class="space-y-2">
              @for (entry of historyChanges() | slice:0:10; track entry.timestamp) {
                <div class="bg-slate-50 rounded-lg p-3">
                  <div class="flex items-center justify-between">
                    <span class="text-xs text-slate-500">{{ entry.timestamp | vertepDate }}</span>
                    <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                          [class.bg-emerald-50]="entry.status === 'HEALTHY'"
                          [class.text-emerald-700]="entry.status === 'HEALTHY'"
                          [class.bg-red-50]="entry.status !== 'HEALTHY'"
                          [class.text-red-700]="entry.status !== 'HEALTHY'">
                      {{ healthLabel(entry.status) | t }}
                    </span>
                  </div>
                  <div class="mt-1 flex flex-wrap gap-1 text-xs text-slate-500">
                    @for (check of objectEntries(entry.checks); track check.key) {
                      <span class="px-1.5 py-0.5 rounded" [attr.title]="check.value[1]"
                            [class.bg-emerald-50]="check.value[0] === true"
                            [class.text-emerald-700]="check.value[0] === true"
                            [class.bg-red-50]="check.value[0] === false"
                            [class.text-red-700]="check.value[0] === false">
                        {{ checkName(check.key) | t }}: {{ checkStatus(check.value[0]) | t }}
                      </span>
                    }
                  </div>
                </div>
              }
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class HealthComponent extends HealthController {}
