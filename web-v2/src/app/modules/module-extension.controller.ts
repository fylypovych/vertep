import { afterRenderEffect, Directive, Component, ElementRef, HostListener, inject, OnDestroy, OnInit, viewChild, signal } from '@angular/core';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { CommonModule } from '@angular/common';
import { ActivatedRoute } from '@angular/router';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';
import { Subscription, of } from 'rxjs';
import { map, switchMap } from 'rxjs/operators';
import { TPipe } from '../core/i18n/t.pipe';
import { ModulesApiService } from '../core/api/modules.api';
import { McThemeService } from '../mc/mc-theme.service';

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
  private apiBase: string | null = null;
  private subscription?: Subscription;
  private readonly frame = viewChild<ElementRef<HTMLIFrameElement>>('frame');
  private readonly theme = inject(McThemeService);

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
    frame.contentWindow.postMessage({ type: 'vertep-module-theme', tokens,
      layout: this.theme.layout(), palette: this.theme.theme() }, '*');
  }

  ngOnInit(): void {
    this.subscription = this.route.paramMap.pipe(
      map(params => params.get('moduleId') || ''),
      switchMap(moduleId => {
        this.moduleId.set(moduleId);
        this.state.set('loading');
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
    if (!source || event.source !== source || !data || data.type !== 'vertep-module-request') return;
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
}
