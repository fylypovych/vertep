import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { JobsApiService } from '../../core/api/jobs.api';
import { ToastService } from '../../core/services/toast.service';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { EmptyStateComponent } from '../../shared/empty-state.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { Job, PublicationResult, Channel } from '../../core/models';
import { statusLabel } from '../../core/presentation';

import { PublishedController } from '../../published/published.controller';

import { JobThumbnailComponent, jobPreview } from '../../shared/job-thumbnail.component';
import { PhotoPostsComponent } from '../../published/photo-posts.component';

@Component({
  selector: 'app-mc-published',
  standalone: true,
  imports: [JobThumbnailComponent, PhotoPostsComponent, TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe, EmptyStateComponent, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="panel-page space-y-6" data-testid="published-page">
      <div class="panel-page-heading flex items-center justify-between">
        <h3 class="text-base font-semibold text-foreground">{{ 'Опубліковані матеріали' | t }}</h3>
        <button (click)="loadPublished()" class="text-sm text-primary hover:underline font-medium">{{ 'Оновити' | t }}</button>
      </div>

      <details class="rounded-xl border border-border bg-card p-3" (toggle)="photoPanelOpened = $any($event.target).open">
        <summary class="cursor-pointer font-medium" data-testid="open-photo-posts">{{ 'Фотодописи й планування' | t }}</summary>
        @if (photoPanelOpened) { <app-photo-posts /> }
      </details>

      <div class="panel-page-filters flex flex-wrap gap-3 mb-4 rounded-lg border border-border bg-card p-3">
        <select [(ngModel)]="filterChannel" (change)="applyFilter()" class="px-3 py-2 border border-border rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-primary">
          <option value="">{{ 'Усі канали' | t }}</option>
          @for (ch of distinctChannels(); track ch) {
            <option [value]="ch">{{ (channelLabel(ch)) | t }}</option>
          }
        </select>
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadPublished()" />
      } @else if (filteredJobs().length === 0) {
        <app-empty-state message="Немає опублікованих матеріалів" />
      } @else {
        <div class="overflow-x-auto rounded-xl border border-border bg-card">
          <table class="w-full min-w-[44rem] text-left text-sm" data-testid="published-table">
            <thead class="border-b border-border text-xs text-muted-foreground">
              <tr>
                <th scope="col" class="px-4 py-3 font-medium">{{ 'Матеріал' | t }}</th>
                <th scope="col" class="px-4 py-3 font-medium">{{ 'Дата' | t }}</th>
                <th scope="col" class="px-4 py-3 font-medium">{{ 'Канали' | t }}</th>
                <th scope="col" class="px-4 py-3 font-medium">{{ 'Статус' | t }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-border">
              @for (job of filteredJobs(); track job.job_id) {
                <tr class="align-top" data-testid="published-row">
                  <td class="px-4 py-3">
                    <div class="flex min-w-0 gap-3">
                      <app-job-thumbnail class="w-24 shrink-0" [jobId]="job.job_id" [artifactId]="preview(job)" />
                      <div class="min-w-0">
                        <p class="break-words font-medium text-foreground">{{ job.topic }}</p>
                        <p class="text-xs text-muted-foreground">{{ job.job_id }}</p>
                        <a [routerLink]="[routePrefix + '/jobs', job.job_id]" class="text-xs font-medium text-primary hover:underline">{{ 'Відкрити завдання' | t }}</a>
                      </div>
                    </div>
                  </td>
                  <td class="whitespace-nowrap px-4 py-3 text-xs text-muted-foreground">{{ publishedAt(job) | vertepDate }}</td>
                  <td class="px-4 py-3">
                    <ul class="space-y-2">
                      @for (result of publicationResults(job); track result.channel) {
                        <li>
                          <span class="font-medium">{{ channelLabel(result.channel) | t }}</span>
                          <span class="ml-2 rounded-full bg-accent px-2 py-0.5 text-xs" [class]="resultClass(result.status)">{{ result.status | t }}</span>
                          @if (result.url) { <a [href]="result.url" target="_blank" rel="noopener noreferrer" class="block break-all text-xs text-primary hover:underline">{{ result.url }}</a> }
                          @if (result.error) { <p class="break-words text-xs text-destructive">{{ result.error }}</p> }
                          @if (result.status === 'FAILED') {
                            <button type="button" (click)="retryChannel(job, result.channel)" [disabled]="retrying() === job.job_id + '-' + result.channel" class="mt-1 rounded bg-warning px-2 py-1 text-xs text-primary-foreground hover:opacity-90 disabled:opacity-50">{{ (retrying() === job.job_id + '-' + result.channel ? '...' : 'Повторити') | t }}</button>
                          }
                        </li>
                      }
                    </ul>
                  </td>
                  <td class="px-4 py-3"><span class="whitespace-nowrap rounded-full bg-accent px-2 py-0.5 text-xs font-medium text-success">{{ jobStatusLabel(job.status) | t }}</span></td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      }
    </div>
  `,
})
export class McPublishedComponent extends PublishedController {
  protected photoPanelOpened = false;
  protected readonly preview = jobPreview;
  /** When the job became published; a job that has not finished shows when it was created. */
  protected publishedAt(job: Job): string {
    return [...(job.event_log ?? [])].reverse().find(event => event.state === 'PUBLISHED')?.timestamp ?? job.created_at;
  }
  protected resultClass(status: string): string {
    return status === 'PUBLISHED' ? 'text-success' : status === 'FAILED' || status === 'NOT_CONFIGURED' ? 'text-destructive' : 'text-warning';
  }
}
