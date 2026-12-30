import { HttpClient, HttpContext } from '@angular/common/http';
import { AfterViewInit, ChangeDetectionStrategy, Component, ElementRef, inject, Input, OnChanges, OnDestroy, signal } from '@angular/core';
import { Subscription } from 'rxjs';
import { BACKGROUND_REQUEST } from '../../core/interceptors/auth.interceptor';

/** Documents whose cover CORE can read. */
export const BOOK_FILE = /\.(pdf|epub|docx|odt|pptx|xlsx)$/i;
export interface BookInfo { title?: string; author?: string; publisher?: string; language?: string; year?: string; pages?: string; cover?: string; }

/** Same limit as the on-demand preview; larger images keep the extension tile. */
// shortcut: the original image is the thumbnail, add server-side resizing if big folders load slowly.
const THUMBNAIL_LIMIT = 25 * 1024 * 1024;

@Component({
  selector: 'app-media-thumbnail',
  standalone: true,
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'flex h-full w-full items-center justify-center overflow-hidden' },
  template: `
    @if (url(); as src) {
      <img class="h-full w-full object-contain" [src]="src" [alt]="name" (error)="clear()" />
    } @else {
      <span class="rounded-md border border-border bg-card px-2 py-1 text-xs font-semibold">{{ extension.toUpperCase() }}</span>
    }
  `,
})
export class MediaThumbnailComponent implements AfterViewInit, OnChanges, OnDestroy {
  @Input({ required: true }) scope!: string;
  @Input({ required: true }) path!: string;
  @Input({ required: true }) name!: string;
  @Input() mime = '';
  @Input() bytes = 0;
  readonly url = signal<string | null>(null);
  private readonly http = inject(HttpClient);
  private readonly host = inject(ElementRef<HTMLElement>);
  private observer: IntersectionObserver | null = null;
  private request: Subscription | null = null;
  private visible = false;

  get extension(): string {
    return this.name?.includes('.') ? this.name.split('.').pop()! : '';
  }

  ngAfterViewInit(): void {
    // Older browsers retain the file's actual extension as the thumbnail.
    if (!('IntersectionObserver' in window)) return;
    this.observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        this.visible = true;
        this.observer?.disconnect();
        this.load();
      }
    });
    this.observer.observe(this.host.nativeElement);
  }

  ngOnChanges(): void {
    this.clear();
    if (this.visible) this.load();
  }

  load(): void {
    if (BOOK_FILE.test(this.name)) {
      this.request = this.http.get<BookInfo>('/api/files/book', {
        params: { scope: this.scope, path: this.path },
        context: new HttpContext().set(BACKGROUND_REQUEST, true),
      }).subscribe({ next: book => this.url.set(book.cover ?? null), error: () => { /* keep extension tile */ } });
      return;
    }
    // Only browser-safe raster images; no arbitrary document/SVG embedding.
    if (!/^image\/(jpeg|png|webp|gif|avif)$/.test(this.mime) || this.bytes > THUMBNAIL_LIMIT) return;
    this.request = this.http.get('/api/files/download', {
      params: { scope: this.scope, path: this.path },
      responseType: 'blob',
      context: new HttpContext().set(BACKGROUND_REQUEST, true),
    }).subscribe({
      next: blob => {
        if (blob.size <= THUMBNAIL_LIMIT) this.url.set(URL.createObjectURL(new Blob([blob], { type: this.mime })));
      },
      error: () => { /* keep extension tile if thumbnail is unavailable */ },
    });
  }

  clear(): void {
    this.request?.unsubscribe();
    this.request = null;
    const url = this.url();
    if (url) URL.revokeObjectURL(url);
    this.url.set(null);
  }

  ngOnDestroy(): void {
    this.observer?.disconnect();
    this.clear();
  }
}
