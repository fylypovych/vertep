import { afterRenderEffect, Directive, Component, ElementRef, HostListener, inject, OnDestroy, OnInit, viewChild, signal } from '@angular/core';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { CommonModule } from '@angular/common';
import { ActivatedRoute, Router } from '@angular/router';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';
import { EMPTY, Observable, Subscription, of } from 'rxjs';
import { finalize, map, switchMap } from 'rxjs/operators';
import { TPipe } from '../core/i18n/t.pipe';
import { ModulesApiService } from '../core/api/modules.api';
import { McThemeService } from '../mc/mc-theme.service';
import { JobsApiService } from '../core/api/jobs.api';
import { Job } from '../core/models';
import { jobActionAllowed } from '../core/presentation';
import { ConfirmService } from '../core/services/confirm.service';
import { PolicyService } from '../core/services/policy.service';
import { I18nService } from '../core/i18n/i18n.service';
import { ToastService } from '../core/services/toast.service';

const MODULE_THEME_TOKENS = ['background', 'foreground', 'card', 'muted', 'muted-foreground',
  'border', 'primary', 'primary-foreground', 'ring'] as const;

type ExtensionState = 'loading' | 'ready' | 'unavailable';

/**
 * Hosts one module UI extension in a sandboxed iframe (scripts only, opaque
 * origin): it cannot read the panel DOM, cookies or session. A missing,
 * disabled or failing extension shows a notice here; the rest of the panel
 * keeps working.
 */
@Directive()
export abstract class ModuleExtensionController implements OnInit, OnDestroy {
  state = signal<ExtensionState>('loading');
  frameUrl = signal<SafeResourceUrl | null>(null);
  moduleId = signal('');
  /** Height reported by an extension that lays itself out as part of the page; null keeps a scrolling frame. */
  contentHeight = signal<number | null>(null);
  private apiBase: string | null = null;
  private subscription?: Subscription;
  private readonly frame = viewChild<ElementRef<HTMLIFrameElement>>('frame');
  private readonly theme = inject(McThemeService);
  private readonly router = inject(Router);
  private readonly jobs = inject(JobsApiService);
  private readonly confirm = inject(ConfirmService);
  private readonly policy = inject(PolicyService);
  private readonly toast = inject(ToastService);
  private readonly i18n = inject(I18nService);
  private jobActionBusy = false;

  constructor(private route: ActivatedRoute, private modules: ModulesApiService, private sanitizer: DomSanitizer,
              private http: HttpClient) {
    afterRenderEffect(() => {
      this.theme.theme();
      this.theme.layout();
      this.syncTheme();
    });
  }

  protected syncTheme(): void {
    const frame = this.frame()?.nativeElement;
    const shell = frame?.closest('.mc-shell');
    if (!frame?.contentWindow || !shell) return;
    const styles = getComputedStyle(shell);
    const tokens = Object.fromEntries(MODULE_THEME_TOKENS.map(name =>
      [name, styles.getPropertyValue('--' + name).trim()]));
    // A frame stays transparent only while both documents use the same color scheme.
    frame.style.colorScheme = parseFloat(tokens['background'].split(' ')[2]) < 50 ? 'dark' : 'light';
    frame.contentWindow.postMessage({ type: 'vertep-module-theme', tokens, seamless: true,
      layout: this.theme.layout(), palette: this.theme.theme() }, '*');
  }

  ngOnInit(): void {
    this.subscription = this.route.paramMap.pipe(
      map(params => params.get('moduleId') || ''),
      switchMap(moduleId => {
        this.moduleId.set(moduleId);
        this.state.set('loading');
        this.contentHeight.set(null);
        return this.modules.uiExtensions().pipe(
          map(list => list.find(item => item.module_id === moduleId && item.url.startsWith('/api/modules/ui/'))),
          switchMap(extension => {
            this.apiBase = extension?.api_base || null;
            return extension
              ? this.modules.entryAvailable(extension.url).pipe(map(ok => ok ? extension.url : null))
              : of(null);
          }));
      }),
    ).subscribe(url => {
      if (url) {
        // Only same-origin, CORE-verified module UI URLs are ever framed.
        this.frameUrl.set(this.sanitizer.bypassSecurityTrustResourceUrl(url));
        this.state.set('ready');
      } else {
        this.state.set('unavailable');
      }
    });
  }

  ngOnDestroy(): void {
    this.subscription?.unsubscribe();
  }

  /**
   * The extension has no network of its own (CSP default-src 'none', opaque origin).
   * It asks the panel by postMessage; the panel answers only its own frame and only
   * for paths inside this module's Gateway API, sent with the user's session — the
   * Gateway and CORE still decide every permission.
   */
  @HostListener('window:message', ['$event'])
  relay(event: MessageEvent): void {
    const source = this.frame()?.nativeElement.contentWindow;
    const data = event.data;
    if (!source || event.source !== source || !data) return;
    if (data.type === 'vertep-module-size') {
      if (Number.isFinite(data.height) && data.height > 0) this.contentHeight.set(Math.min(data.height, 100_000));
      return;
    }
    if (data.type === 'vertep-module-job') {
      this.jobAction(String(data.job_id || ''), String(data.action || ''), data.version);
      return;
    }
    if (data.type === 'vertep-module-image') {
      this.jobImage(source, String(data.job_id || ''), String(data.artifact_id || ''));
      return;
    }
    if (data.type !== 'vertep-module-request') return;
    const reply = (status: number, body: unknown) =>
      source.postMessage({ type: 'vertep-module-response', id: data.id, status, body }, '*');
    const method = String(data.method || 'GET').toUpperCase();
    const path = typeof data.path === 'string' ? data.path : '';
    const base = this.apiBase;
    const pathOnly = path.split('?')[0];
    if (!base || !['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
        || !(pathOnly === base || pathOnly.startsWith(base + '/'))
        || pathOnly.includes('..') || pathOnly.slice(base.length).includes('//') || path.includes('#')) {
      reply(403, { detail: 'Request outside this module API' });
      return;
    }
    this.http.request(method, path, { body: data.body ?? null, observe: 'response' }).subscribe({
      next: (response) => reply(response.status, response.body),
      error: (error: HttpErrorResponse) => reply(error.status || 503, error.error ?? null),
    });
  }

  /** The Storyboard extension has no network: the panel reads a frame as the user and hands over a small copy. */
  private jobImage(source: Window, jobId: string, artifactId: string): void {
    if (this.moduleId() !== 'storyboard' || !jobId || !artifactId) return;
    this.jobs.downloadArtifact(jobId, artifactId).pipe(
      switchMap(blob => /^image\/(png|jpeg|webp)$/.test(blob.type) ? createImageBitmap(blob, { resizeWidth: 320 }) : EMPTY),
    ).subscribe({
      next: bitmap => {
        const canvas = document.createElement('canvas');
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
        canvas.getContext('2d')?.drawImage(bitmap, 0, 0);
        bitmap.close();
        source.postMessage({ type: 'vertep-module-image', job_id: jobId, artifact_id: artifactId, src: canvas.toDataURL('image/jpeg', 0.8) }, '*');
      },
      error: () => undefined, // the scene keeps its text
    });
  }

  /**
   * The Storyboard extension may only ask for a job action. The panel reads the job
   * itself, checks its status and the user's rights, and acts after the user's answer.
   */
  private jobAction(jobId: string, action: string, shownVersion: unknown): void {
    if (this.moduleId() !== 'storyboard' || !jobId || this.jobActionBusy) return;
    if (action === 'open') { void this.router.navigate(['/mc/jobs', jobId]); return; }
    this.jobActionBusy = true;
    this.jobs.get(jobId).subscribe({
      next: job => { this.jobActionBusy = false; this.runJobAction(job, action, shownVersion); },
      error: err => { this.jobActionBusy = false; this.toast.show(err.message || 'Помилка дії', 'error'); },
    });
  }

  /** The panel names the target itself: an extension may show one job and ask for another. */
  private runJobAction(job: Job, action: string, shownVersion: unknown): void {
    const version = job.active_storyboard_version;
    // The user decides about the version the extension showed, not one created since.
    const review = version === shownVersion && (job.status === 'STORYBOARD_PENDING_APPROVAL' || job.status === 'STORYBOARD_READY') && !!version;
    const target = [`«${job.topic}»`, job.job_id, job.brand_id, version && `v${version}`].filter(Boolean).join(' · ');
    const actions: Record<string, { allowed: boolean; right: string; title: string; message: string; run: () => Observable<unknown> }> = {
      approve: { allowed: review, right: 'approve_job', title: 'Затвердити розкадровку', message: 'Затвердити поточну версію розкадровки?',
        run: () => this.jobs.approveStoryboard(job.job_id, version!, job.active_image_version) },
      revision: { allowed: review, right: 'approve_job', title: '', message: '', run: () => {
        const revision = window.prompt(`${this.i18n.t('Опишіть потрібні зміни до розкадровки:')}\n${target}`)?.trim();
        return revision ? this.jobs.regenerateStoryboard(job.job_id, version!, revision) : of(null);
      } },
      reject: { allowed: review, right: 'approve_job', title: 'Відхилити розкадровку', message: 'Відхилити поточну версію розкадровки?',
        run: () => this.jobs.rejectStoryboard(job.job_id, version!) },
      retry: { allowed: jobActionAllowed('retry', job.status), right: 'retry_job', title: 'Повторити завдання',
        message: 'Спробувати виконати завдання ще раз?', run: () => this.jobs.retry(job.job_id) },
      delete: { allowed: jobActionAllowed('delete', job.status), right: 'delete_job', title: 'Видалити завдання',
        message: 'Видалити завдання разом із розкадровкою?', run: () => this.jobs.delete(job.job_id) },
    };
    const chosen = Object.hasOwn(actions, action) ? actions[action] : null;
    if (!chosen) return;
    const right = this.policy.can(chosen.right, job.brand_id);
    const denied = !chosen.allowed ? 'Стан завдання змінився. Список оновлено.' : right.allowed ? null : right.reason || 'Помилка дії';
    if (denied) { this.toast.show(denied, 'error'); this.jobDone(job.job_id); return; }
    (chosen.title ? this.confirm.confirm({ title: chosen.title, message: `${this.i18n.t(chosen.message)} ${target}` }) : of(true)).subscribe(ok => {
      if (!ok) return;
      this.jobActionBusy = true;
      chosen.run().pipe(finalize(() => { this.jobActionBusy = false; this.jobDone(job.job_id); })).subscribe({
        error: err => this.toast.show(err.message || 'Помилка дії', 'error'),
      });
    });
  }

  private jobDone(jobId: string): void {
    this.frame()?.nativeElement.contentWindow?.postMessage({ type: 'vertep-module-job-done', job_id: jobId }, '*');
  }
}
