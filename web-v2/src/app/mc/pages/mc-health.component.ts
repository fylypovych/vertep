import { Component } from '@angular/core';
import { TPipe } from '../../core/i18n/t.pipe';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { IntegrationsSectionComponent } from '../../settings/sections/integrations.section';
import { HealthController } from '../../health/health.controller';

@Component({
  selector: 'app-mc-health',
  standalone: true,
  imports: [TPipe, CommonModule, RouterLink, VertepDatePipe, LoadingStateComponent, ErrorStateComponent, IntegrationsSectionComponent],
  template: `
    <div class="mc-health-grid grid gap-4" data-testid="health-page">
      <div class="flex items-center justify-between">
        <h3 class="text-lg font-semibold text-foreground">{{ 'Стан системи' | t }}</h3>
        <a [href]="grafanaUrl()" target="_blank" class="text-sm text-success hover:text-foreground font-medium">Grafana</a>
      </div>

      @if (healthState.loading() && !healthState.data()) {
        <app-loading-state />
      } @else if (healthState.failed()) {
        <app-error-state [message]="healthState.error()!" (retry)="loadHealth()" />
      } @else {
        <div class="grid grid-cols-2 sm:grid-cols-3 gap-3 ">
          <div class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground mb-1">{{ 'Загальний стан' | t }}</p>
            <p class="text-sm font-medium" [class.text-success]="healthOk()" [class.text-destructive]="!healthOk()">{{ healthLabel(healthStatus()) | t }}</p>
          </div>
          <div class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground mb-1">{{ 'Сервіс' | t }}</p>
            <p class="text-sm font-medium text-foreground">{{ (service() === 'core' ? 'Основний вузол' : service()) | t }}</p>
          </div>
          <div class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground mb-1">{{ 'Активних завдань' | t }}</p>
            <p class="text-sm font-medium text-foreground">{{ jobsCount() }}</p>
          </div>
        </div>

        <div class="">
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Перевірки' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            @for (check of checks(); track check.key) {
              <div class="flex flex-wrap items-center justify-between gap-2 bg-card border border-border rounded-lg p-3">
                <span class="text-sm text-foreground">{{ checkName(check.key) | t }}</span>
                <div class="flex items-center gap-2">
                  <span class="text-xs text-muted-foreground" [attr.title]="check.value[1]">{{ checkReason(check.value[1]) | t }}</span>
                  @if (check.value[1] === 'health_gpu_model_missing' && policy.userRole() === 'admin') {
                    <a [routerLink]="settingsPath()" [queryParams]="comfyuiQueryParams()" fragment="comfyui-checkpoint" class="text-xs text-success hover:underline"
                       data-testid="health-comfyui-settings">{{ 'Налаштувати модель ComfyUI' | t }}</a>
                  }
                  @if (check.required === false && check.value[0] !== null) { <span class="text-xs text-muted-foreground">{{ 'Необов’язкова перевірка' | t }}</span> }
                  <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                        [class.mc-health-ok-surface]="check.value[0] === true"
                        [class.text-success]="check.value[0] === true"
                        [class.mc-health-error-surface]="check.value[0] === false"
                        [class.text-destructive]="check.value[0] === false">
                    {{ (check.value[1] === 'health_gpu_model_missing' ? 'Потрібна модель' : checkStatus(check.value[0])) | t }}
                  </span>
                </div>
              </div>
            }
          </div>
        </div>

        <div class="">
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Метрики' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'Всього завдань' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['jobs_total'] || 0 }}</p>
            </div>
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'Готові до виконання' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['queue_ready'] || 0 }}</p>
            </div>
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'В обробці' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['queue_inflight'] || 0 }}</p>
            </div>
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'Воркери онлайн' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['workers_online'] || 0 }}</p>
            </div>
          </div>

          @if (jobsByStatus().length > 0) {
            <div class="mt-4">
              <h5 class="text-xs font-medium text-muted-foreground mb-2">{{ 'Завдання за станом' | t }}</h5>
              <div class="flex flex-wrap gap-2">
                @for (item of jobsByStatus(); track item.status) {
                  <span class="px-2 py-1 rounded-full text-xs"
                        [class.mc-health-ok-surface]="item.count > 0 && ['READY', 'PUBLISHED'].includes(item.status)"
                        [class.text-success]="item.count > 0 && ['READY', 'PUBLISHED'].includes(item.status)"
                        [class.mc-health-error-surface]="item.count > 0 && ['FAILED', 'CANCELLED'].includes(item.status)"
                        [class.text-destructive]="item.count > 0 && ['FAILED', 'CANCELLED'].includes(item.status)"
                        [class.bg-secondary]="!['READY', 'PUBLISHED', 'FAILED', 'CANCELLED'].includes(item.status) || item.count === 0"
                        [class.text-muted-foreground]="!['READY', 'PUBLISHED', 'FAILED', 'CANCELLED'].includes(item.status) || item.count === 0">
                    {{ (item.status) | t }}: {{ item.count }}
                  </span>
                }
              </div>
            </div>
          }
        </div>

        <div>
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Несправності за останню добу' | t }}</h4>
          @if (historyState.loading() && !historyState.data().length) {
            <div class="animate-pulse bg-secondary rounded-lg h-20"></div>
          } @else if (historyState.failed()) {
            <app-error-state [message]="historyState.error()!" (retry)="loadHistory()" />
          } @else if (historyState.data().length === 0) {
            <p class="text-sm text-muted-foreground">{{ 'Несправностей не зафіксовано' | t }}</p>
          } @else {
            <div class="space-y-2">
              @for (entry of historyChanges() | slice:0:10; track entry.timestamp) {
                <div class="bg-secondary rounded-lg p-3">
                  <div class="flex items-center justify-between">
                    <span class="text-xs text-muted-foreground">{{ entry.timestamp | vertepDate }}</span>
                    <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                          [class.mc-health-ok-surface]="entry.status === 'HEALTHY'"
                          [class.text-success]="entry.status === 'HEALTHY'"
                          [class.mc-health-error-surface]="entry.status !== 'HEALTHY'"
                          [class.text-destructive]="entry.status !== 'HEALTHY'">
                      {{ healthLabel(entry.status) | t }}
                    </span>
                  </div>
                  <div class="mt-1 flex flex-wrap gap-1 text-xs text-muted-foreground">
                    @for (check of objectEntries(entry.checks); track check.key) {
                      <span class="px-1.5 py-0.5 rounded" [attr.title]="check.value[1]"
                            [class.mc-health-ok-surface]="check.value[0] === true"
                            [class.text-success]="check.value[0] === true"
                            [class.mc-health-error-surface]="check.value[0] === false"
                            [class.text-destructive]="check.value[0] === false">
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
      @if (policy.userRole() === 'admin') { <app-settings-integrations /> }
    </div>
  `,
})
export class McHealthComponent extends HealthController {}
