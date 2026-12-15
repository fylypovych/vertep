import { panelRoutePrefix } from '../core/services/ui-version.service';
import { TPipe } from '../core/i18n/t.pipe';
import { Directive, OnInit, inject, signal } from '@angular/core';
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

@Directive()
export abstract class PublishedController implements OnInit {
  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }
  loading = signal(false);
  error = signal<string | null>(null);
  publishedJobs = signal<Job[]>([]);
  filteredJobs = signal<Job[]>([]);
  publishedJobsAll = signal<Job[]>([]);
  filterChannel = '';
  retrying = signal<string | null>(null);

  channelLabels: Record<string, string> = {
    youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram',
    facebook: 'Facebook', threads: 'Threads', telegram: 'Telegram',
  };

  constructor(private jobsApi: JobsApiService, private toast: ToastService) {}

  ngOnInit(): void {
    this.loadPublished();
  }

  loadPublished(): void {
    this.loading.set(true);
    this.error.set(null);
    this.jobsApi.list().subscribe({
      next: (jobs) => {
        const published = jobs.filter(j => j.status === 'PUBLISHED' || (j.published_to && j.published_to.length > 0));
        this.publishedJobsAll.set(published);
        this.applyFilter();
        this.loading.set(false);
      },
      error: (err) => {
        this.error.set(err.message || 'Не вдалося завантажити публікації');
        this.loading.set(false);
      },
    });
  }

  applyFilter(): void {
    const all = this.publishedJobsAll();
    if (!this.filterChannel) {
      this.publishedJobs.set(all);
      this.filteredJobs.set(all);
      return;
    }
    const filtered = all.filter(job => {
      const results = job.publication_results || {};
      return results[this.filterChannel]?.status === 'PUBLISHED';
    });
    this.publishedJobs.set(filtered);
    this.filteredJobs.set(filtered);
  }

  distinctChannels(): string[] {
    const channels = new Set<string>();
    for (const job of this.publishedJobsAll()) {
      const results = job.publication_results || {};
      for (const ch in results) {
        channels.add(ch);
      }
    }
    return Array.from(channels).sort();
  }

  channelLabel(channel: string): string {
    return this.channelLabels[channel] || channel.charAt(0).toUpperCase() + channel.slice(1);
  }

  publicationResults(job: Job): PublicationResult[] {
    const results: PublicationResult[] = [];
    const pub = job.publication_results || {};
    for (const channel in pub) {
      const result = pub[channel] as PublicationResult;
      results.push({
        channel,
        status: result?.status || 'unknown',
        url: result?.url,
        error: result?.error,
      });
    }
    return results;
  }

  retryChannel(job: Job, channel: string): void {
    const key = job.job_id + '-' + channel;
    this.retrying.set(key);
    this.jobsApi.publish(job.job_id, [channel]).subscribe({
      next: () => {
        this.toast.show(`Канал ${channel} повторно опубліковано`, 'success');
        this.retrying.set(null);
        this.loadPublished();
      },
      error: (err) => {
        this.toast.show(err.message || 'Помилка повторення публікації', 'error');
        this.retrying.set(null);
      },
    });
  }

  jobStatusLabel(status: string): string { return statusLabel(status); }
}
