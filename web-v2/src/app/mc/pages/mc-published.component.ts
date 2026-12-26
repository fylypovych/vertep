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

import { PhotoPostsComponent } from '../../published/photo-posts.component';

@Component({
  selector: 'app-mc-published',
  standalone: true,
  imports: [PhotoPostsComponent, TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe, EmptyStateComponent, LoadingStateComponent, ErrorStateComponent],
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
        <div class="space-y-3">
          @for (job of filteredJobs(); track job.job_id) {
            <div class="bg-card rounded-xl border border-border p-4">
              <div class="flex flex-wrap items-start justify-between gap-2 mb-3">
                <div>
                  <p class="text-sm font-medium text-foreground">{{ job.topic }}</p>
                  <p class="text-xs text-muted-foreground">ID: {{ job.job_id }} · {{ job.created_at | vertepDate }}</p>
                </div>
                <span class="px-2 py-0.5 rounded-full text-xs font-medium bg-accent text-success">
                  {{ (jobStatusLabel(job.status)) | t }}
                </span>
              </div>

              <div class="space-y-2">
                @for (result of publicationResults(job); track result.channel) {
                  <div class="bg-secondary rounded-lg p-3 flex flex-wrap items-center justify-between gap-2 min-w-0">
                    <div>
                      <span class="text-sm font-medium text-foreground">{{ (channelLabel(result.channel)) | t }}</span>
                      @if (result.url) {
                        <a [href]="result.url" target="_blank" rel="noopener noreferrer" class="text-xs text-primary hover:underline ml-2 break-all">{{ result.url }}</a>
                      }
                      @if (result.error) {
                        <p class="text-xs text-destructive mt-0.5">{{ result.error }}</p>
                      }
                    </div>
                    <div class="flex items-center gap-2">
                      <span class="px-2 py-1 rounded-full text-xs font-medium"
                            [class.bg-accent]="result.status === 'PUBLISHED'"
                            [class.text-success]="result.status === 'PUBLISHED'"
                            [class.bg-destructive/10]="result.status === 'FAILED' || result.status === 'NOT_CONFIGURED'"
                            [class.text-destructive]="result.status === 'FAILED' || result.status === 'NOT_CONFIGURED'"
                            [class.bg-accent]="result.status !== 'PUBLISHED' && result.status !== 'FAILED' && result.status !== 'NOT_CONFIGURED'"
                            [class.text-warning]="result.status !== 'PUBLISHED' && result.status !== 'FAILED' && result.status !== 'NOT_CONFIGURED'">
                        {{ (result.status) | t }}
                      </span>
                      @if (result.status === 'FAILED') {
                        <button (click)="retryChannel(job, result.channel)" [disabled]="retrying() === job.job_id + '-' + result.channel" class="text-xs px-2 py-1 bg-warning text-primary-foreground rounded hover:opacity-90 disabled:opacity-50">
                          {{ (retrying() === job.job_id + '-' + result.channel ? '...' : 'Повторити') | t }}
                        </button>
                      }
                    </div>
                  </div>
                }
              </div>

              <div class="mt-3">
                <a [routerLink]="[routePrefix + '/jobs', job.job_id]" class="text-xs text-primary hover:underline font-medium">{{ 'Відкрити завдання' | t }}</a>
              </div>
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class McPublishedComponent extends PublishedController {
  protected photoPanelOpened = false;}
