import { panelRoutePrefix } from '../core/services/ui-version.service';
import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { JobsApiService } from '../core/api/jobs.api';
import { ToastService } from '../core/services/toast.service';
import { VertepDatePipe } from '../shared/vertep-date.pipe';
import { EmptyStateComponent } from '../shared/empty-state.component';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';
import { Job, PublicationResult, Channel } from '../core/models';
import { statusLabel } from '../core/presentation';

import { PublishedController } from './published.controller';

import { PhotoPostsComponent } from './photo-posts.component';

@Component({
  selector: 'app-published',
  standalone: true,
  imports: [PhotoPostsComponent, TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe, EmptyStateComponent, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="panel-page space-y-6" data-testid="published-page">
      <div class="panel-page-heading flex items-center justify-between">
        <h3 class="text-lg font-semibold text-slate-900">{{ 'Опубліковані матеріали' | t }}</h3>
        <button (click)="loadPublished()" class="text-sm text-emerald-600 hover:text-emerald-700 font-medium">{{ 'Оновити' | t }}</button>
      </div>

      <details class="rounded-lg border p-2" (toggle)="photoPanelOpened = $any($event.target).open">
        <summary class="cursor-pointer font-medium" data-testid="open-photo-posts">{{ 'Фотодописи й планування' | t }}</summary>
        @if (photoPanelOpened) { <app-photo-posts /> }
      </details>

      <div class="panel-page-filters flex gap-4 mb-4">
        <select [(ngModel)]="filterChannel" (change)="applyFilter()" class="px-3 py-2 border border-slate-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500">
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
            <div class="bg-white rounded-xl border border-slate-200 p-4">
              <div class="flex items-start justify-between mb-3">
                <div>
                  <p class="text-sm font-medium text-slate-900">{{ job.topic }}</p>
                  <p class="text-xs text-slate-500">ID: {{ job.job_id }} · {{ job.created_at | vertepDate }}</p>
                </div>
                <span class="px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-50 text-emerald-700">
                  {{ (jobStatusLabel(job.status)) | t }}
                </span>
              </div>

              <div class="space-y-2">
                @for (result of publicationResults(job); track result.channel) {
                  <div class="bg-slate-50 rounded-lg p-3 flex items-center justify-between">
                    <div>
                      <span class="text-sm font-medium text-slate-900">{{ (channelLabel(result.channel)) | t }}</span>
                      @if (result.url) {
                        <a [href]="result.url" target="_blank" class="text-xs text-emerald-600 hover:text-emerald-700 ml-2">{{ result.url }}</a>
                      }
                      @if (result.error) {
                        <p class="text-xs text-red-600 mt-0.5">{{ result.error }}</p>
                      }
                    </div>
                    <div class="flex items-center gap-2">
                      <span class="px-2 py-1 rounded-full text-xs font-medium"
                            [class.bg-emerald-50]="result.status === 'PUBLISHED'"
                            [class.text-emerald-700]="result.status === 'PUBLISHED'"
                            [class.bg-red-50]="result.status === 'FAILED' || result.status === 'NOT_CONFIGURED'"
                            [class.text-red-700]="result.status === 'FAILED' || result.status === 'NOT_CONFIGURED'"
                            [class.bg-amber-50]="result.status !== 'PUBLISHED' && result.status !== 'FAILED' && result.status !== 'NOT_CONFIGURED'"
                            [class.text-amber-700]="result.status !== 'PUBLISHED' && result.status !== 'FAILED' && result.status !== 'NOT_CONFIGURED'">
                        {{ (result.status) | t }}
                      </span>
                      @if (result.status === 'FAILED') {
                        <button (click)="retryChannel(job, result.channel)" [disabled]="retrying() === job.job_id + '-' + result.channel" class="text-xs px-2 py-1 bg-amber-600 text-white rounded hover:bg-amber-700 disabled:opacity-50">
                          {{ (retrying() === job.job_id + '-' + result.channel ? '...' : 'Повторити') | t }}
                        </button>
                      }
                    </div>
                  </div>
                }
              </div>

              <div class="mt-3">
                <a [routerLink]="[routePrefix + '/jobs', job.job_id]" class="text-xs text-emerald-600 hover:text-emerald-700 font-medium">{{ 'Відкрити завдання' | t }}</a>
              </div>
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class PublishedComponent extends PublishedController {
  protected photoPanelOpened = false;}
