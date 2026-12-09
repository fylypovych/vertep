import { Component } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { LogsComponent } from '../../logs/logs.component';
import { EmptyStateComponent } from '../../shared/empty-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';

@Component({
  selector: 'app-mc-logs',
  standalone: true,
  imports: [TPipe, FormsModule, RouterModule, EmptyStateComponent, ErrorStateComponent, LoadingStateComponent, VertepDatePipe],
  template: `
    <div class="space-y-5" data-testid="logs-page">
      <div class="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h3 class="text-lg font-semibold text-foreground">{{ 'Логи' | t }}</h3>
          <p class="mt-1 text-sm text-muted-foreground">{{ 'Події CORE і підключених вузлів' | t }}</p>
        </div>

        <form class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5" (ngSubmit)="loadLogs()">
          <label class="text-xs text-muted-foreground">
            {{ 'Рівень' | t }}
            <select [(ngModel)]="level" name="level" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm text-foreground">
              <option value="">{{ 'Усі' | t }}</option>
              <option value="DEBUG">DEBUG</option>
              <option value="INFO">INFO</option>
              <option value="WARNING">WARNING</option>
              <option value="ERROR">ERROR</option>
              <option value="CRITICAL">CRITICAL</option>
            </select>
          </label>
          <label class="text-xs text-muted-foreground">
            Job ID
            <input [(ngModel)]="jobId" name="jobId" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm text-foreground" />
          </label>
          <label class="text-xs text-muted-foreground">
            {{ 'Вузол' | t }}
            <input [(ngModel)]="nodeName" name="nodeName" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm text-foreground" />
          </label>
          <label class="text-xs text-muted-foreground">
            {{ 'Кількість' | t }}
            <select [(ngModel)]="limit" name="limit" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm text-foreground">
              <option [ngValue]="100">100</option>
              <option [ngValue]="200">200</option>
              <option [ngValue]="500">500</option>
              <option [ngValue]="1000">1000</option>
            </select>
          </label>
          <button type="submit" [disabled]="logsState.loading()" class="self-end rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-60">
            {{ 'Оновити' | t }}
          </button>
        </form>
      </div>

      @if (logsState.loading()) {
        <app-loading-state />
      } @else if (logsState.failed()) {
        <app-error-state [message]="logsState.error()!" (retry)="loadLogs()" />
      } @else if (logsState.data().length === 0) {
        <app-empty-state message="Логів не знайдено" />
      } @else {
        <div class="overflow-x-auto rounded-xl border border-border bg-card" data-testid="logs-table">
          <table class="min-w-full divide-y divide-border text-left text-sm">
            <thead class="bg-muted/50 text-xs uppercase text-muted-foreground">
              <tr>
                <th class="px-4 py-3 font-medium">{{ 'Час' | t }}</th>
                <th class="px-4 py-3 font-medium">{{ 'Рівень' | t }}</th>
                <th class="px-4 py-3 font-medium">{{ 'Джерело' | t }}</th>
                <th class="px-4 py-3 font-medium">{{ 'Повідомлення' | t }}</th>
                <th class="px-4 py-3 font-medium">{{ 'Зв\\'язок' | t }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-border">
              @for (entry of logsState.data(); track entry.cursor || (entry.timestamp + '_' + entry.logger + '_' + entry.message)) {
                <tr class="align-top hover:bg-muted/30">
                  <td class="whitespace-nowrap px-4 py-3 text-xs text-muted-foreground font-mono">{{ entry.timestamp | vertepDate }}</td>
                  <td class="px-4 py-3">
                    <span class="rounded-full px-2 py-1 text-xs font-medium" [class]="levelClass(entry.level)">
                      {{ entry.level }}
                    </span>
                  </td>
                  <td class="px-4 py-3 text-xs text-muted-foreground">
                    @if (entry.node_name) {
                      <a [routerLink]="['/mc/workers', entry.node_name]" class="block text-primary hover:underline">{{ entry.node_name }}</a>
                    } @else {
                      <div class="text-foreground">{{ entry.logger || 'CORE' }}</div>
                    }
                    @if (entry.actor) { <div class="text-muted-foreground">{{ 'Користувач:' | t }} {{ entry.actor }}</div> }
                  </td>
                  <td class="min-w-80 px-4 py-3 text-foreground">
                    @if (entry.alert_type; as type) {
                      <div class="font-medium" [attr.title]="type">{{ (alertTypeLabels[type] || type) | t }}</div>
                    }
                    <div class="whitespace-pre-wrap break-words">{{ (entry.message) | t }}</div>
                    @if (entry.exception) {
                      <pre class="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-destructive/10 p-2 text-xs text-destructive">{{ entry.exception }}</pre>
                    }
                  </td>
                  <td class="px-4 py-3 text-xs">
                    @if (entry.job_id) {
                      <a [routerLink]="['/mc/jobs', entry.job_id]" class="block text-primary hover:underline">Job {{ entry.job_id }}</a>
                    }
                    @if (entry.action) { <div class="text-muted-foreground">{{ entry.action }}</div> }
                    @if (entry.alert_state; as state) {
                      <div class="text-muted-foreground">{{ 'Стан:' | t }} {{ (alertStateLabels[state] || state) | t }}</div>
                    }
                    @if (entry.alert_id && entry.alert_state === 'firing') {
                      <button type="button" (click)="acknowledge(entry.alert_id)" [disabled]="acknowledging() !== null"
                              [attr.data-testid]="'alert-ack-' + entry.alert_id"
                              class="mt-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground hover:bg-muted/50 disabled:opacity-50">
                        {{ 'Підтвердити' | t }}
                      </button>
                    }
                  </td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        @if (hasMore()) {
          <div class="flex justify-center">
            <button type="button" (click)="loadOlder()" [disabled]="loadingOlder()"
                    data-testid="logs-load-older"
                    class="rounded-lg border border-border bg-card px-4 py-2 text-sm font-medium text-foreground hover:bg-muted/50 disabled:opacity-50">
              {{ (loadingOlder() ? 'Завантаження…' : 'Показати старіші') | t }}
            </button>
          </div>
        }
      }
    </div>
  `,
})
export class McLogsComponent extends LogsComponent {}
