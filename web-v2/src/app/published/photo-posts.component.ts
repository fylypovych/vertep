import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, inject, OnDestroy, OnInit, signal } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { catchError, firstValueFrom } from 'rxjs';
import { BaseApiService } from '../core/api/base-api.service';
import { ResourcesApiService } from '../core/api/resources.api';
import { Brand, Channel } from '../core/models';
import { TPipe } from '../core/i18n/t.pipe';
import { I18nService } from '../core/i18n/i18n.service';

interface PreviewRow {
  key: string;
  text: string;
  filename: string;
  status: string;
  error?: string;
  thumbnail_base64?: string;
}
interface ImportResult {
  rows: PreviewRow[];
  ready_count: number;
  duplicate_count: number;
  error_count: number;
  committed: boolean;
  draft_ids: string[];
}
type ImportResponse = Omit<ImportResult, 'committed'> & { committed?: boolean };

interface Outcome {
  id: string;
  platform: string;
  status: string;
  external_id?: string;
  url?: string;
  error?: string;
}
interface PhotoPost {
  id: string;
  text: string;
  filename: string;
  state: string;
  scheduled_at?: string;
  channels: Outcome[];
}

@Component({
  selector: 'app-photo-posts',
  standalone: true,
  imports: [FormsModule, NgTemplateOutlet, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './photo-posts.component.html',
  styles: [`
    :host { display:block; min-width:0; }
    .photo-calendar { display:grid; grid-template-columns:repeat(7,minmax(0,1fr)); gap:.5rem; }
    .photo-calendar-day { min-width:0; min-height:7rem; }
    .photo-post-image { width:6rem; height:6rem; object-fit:cover; }
    .photo-calendar-entry { overflow-wrap:anywhere; }
    @media(max-width:900px) { .photo-calendar { grid-template-columns:1fr; } .photo-calendar-day { min-height:0; } }
  `],
})
export class PhotoPostsComponent implements OnInit, OnDestroy {
  private readonly base = inject(BaseApiService);
  private readonly i18n = inject(I18nService);
  private readonly resources = inject(ResourcesApiService);
  private readonly http = inject(HttpClient);
  private readonly api = this.base.url + '/publisher/photo-posts';

  protected readonly brands = signal<Brand[]>([]);
  protected readonly channels = signal<Channel[]>([]);
  protected readonly posts = signal<PhotoPost[]>([]);
  protected readonly schedulingAvailable = signal(false);
  protected readonly weekStart = signal(this.monday(new Date()));
  protected readonly calendarDays = computed(() => {
    const start = this.weekStart();
    const groups = Array.from({ length: 7 }, (_, index) => {
      const date = new Date(start);
      date.setDate(start.getDate() + index);
      const next = new Date(date);
      next.setDate(date.getDate() + 1);
      const posts = this.posts().filter(post => {
        if (!post.scheduled_at) return false;
        const timestamp = Date.parse(post.scheduled_at);
        return timestamp >= date.getTime() && timestamp < next.getTime();
      }).sort((a, b) => Date.parse(a.scheduled_at!) - Date.parse(b.scheduled_at!));
      return { date, posts };
    });
    return groups;
  });
  protected readonly weekScheduled = computed(() => this.calendarDays().reduce((sum, day) => sum + day.posts.filter(post => post.state === 'scheduled').length, 0));

  protected moveWeek(days: number): void {
    const date = new Date(this.weekStart());
    date.setDate(date.getDate() + days);
    this.weekStart.set(date);
  }

  protected channelNames(post: PhotoPost): string {
    return [...new Set(post.channels.map(channel => channel.platform))].join(', ');
  }

  /** The full post, with its text, channels and actions, is in the list below the calendar. */
  protected openPost(post: PhotoPost): void {
    const target = globalThis.document.getElementById('photo-post-' + post.id);
    target?.scrollIntoView({ block: 'center' });
    target?.focus({ preventScroll: true });
  }

  protected resetWeek(): void { this.weekStart.set(this.monday(new Date())); }

  protected calendarDate(date: Date, options: Intl.DateTimeFormatOptions): string {
    return date.toLocaleDateString(this.i18n.locale, options);
  }

  protected calendarTime(instant: string): string {
    return new Date(instant).toLocaleTimeString(this.i18n.locale, { hour: '2-digit', minute: '2-digit' });
  }

  private monday(date: Date): Date {
    const local = new Date(date);
    local.setHours(0, 0, 0, 0);
    local.setDate(local.getDate() - ((local.getDay() + 6) % 7));
    return local;
  }

  protected readonly selected = signal<ReadonlySet<string>>(new Set());
  protected readonly selectedChannels = signal<ReadonlySet<string>>(new Set());
  protected readonly preview = signal<ImportResult | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  protected readonly notice = signal('');
  protected readonly document = signal<File | null>(null);
  protected readonly zip = signal<File | null>(null);
  protected readonly folder = signal<File[]>([]);
  protected readonly timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  protected brandId = '';
  protected scheduledLocal = '';

  ngOnInit(): void {
    void this.run(async () => this.brands.set(await firstValueFrom(this.resources.brands())));
  }

  private async run(action: () => Promise<void>): Promise<void> {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    this.notice.set('');
    try {
      await action();
    } catch (error) {
      this.error.set(error instanceof Error ? error.message : 'Операцію не виконано');
    } finally {
      this.busy.set(false);
    }
  }

  protected changeBrand(id: string): void {
    if (this.busy()) return;
    this.brandId = id;
    this.channels.set([]);
    this.posts.set([]);
    this.schedulingAvailable.set(false);
    this.selected.set(new Set());
    this.selectedChannels.set(new Set());
    this.preview.set(null);
    if (!id) return;
    void this.run(async () => {
      const [channels] = await Promise.all([
        firstValueFrom(this.resources.channels(id)),
        this.reload(),
      ]);
      this.channels.set(channels.filter(ch =>
        ch.enabled && ['facebook', 'instagram'].includes(ch.channel_type.toLowerCase())));
    });
  }

  private async reload(): Promise<void> {
    const response = await firstValueFrom(this.http.get<{ items: PhotoPost[]; scheduling_available?: boolean }>(this.api, {
      headers: this.base.headers(),
      params: { brand_id: this.brandId },
    }).pipe(catchError(this.base.handleError)));
    this.schedulingAvailable.set(response.scheduling_available === true);
    this.posts.set(response.items);
    const valid = new Set(response.items.filter(post => this.canSchedule(post)).map(post => post.id));
    this.selected.update(ids => new Set([...ids].filter(id => valid.has(id))));
  }

  protected refresh(): void {
    if (this.brandId) void this.run(() => this.reload());
  }

  protected pick(event: Event, type: 'document' | 'zip' | 'folder'): void {
    const files = Array.from((event.target as HTMLInputElement).files ?? []);
    if (type === 'document') this.document.set(files[0] ?? null);
    if (type === 'zip') {
      this.zip.set(files[0] ?? null);
      this.folder.set([]);
    }
    if (type === 'folder') {
      this.folder.set(files);
      this.zip.set(null);
    }
    this.preview.set(null);
  }

  protected importPosts(commit: boolean): void {
    const document = this.document();
    const zip = this.zip();
    const folder = this.folder();
    const preview = this.preview();
    if (!document || (!zip && !folder.length) || !this.brandId ||
        (commit && (!preview?.ready_count || preview.committed))) return;
    void this.run(async () => {
      const body = new FormData();
      body.append('brand_id', this.brandId);
      body.append('document', document);
      if (zip) body.append('images', zip);
      else for (const file of folder) body.append('image_files', file);
      const operation = commit ? 'commit' : 'preview';
      const response = await firstValueFrom(this.http.post<ImportResponse>(
        this.api + '/import/' + operation, body, {
          headers: this.base.headers().delete('Content-Type'),
        },
      ).pipe(catchError(this.base.handleError)));
      // Publisher and Web UI can be upgraded independently. Older Publisher
      // responses lack the flag, but successful calls still identify the operation.
      const result = { ...response, committed: response.committed ?? commit };
      this.preview.set(result);
      if (result.committed) {
        this.notice.set('Імпортовано лише чернетки');
        await this.reload();
        this.selected.set(new Set(result.draft_ids));
      }
    });
  }

  protected readonly newPhoto = signal<File | null>(null);
  protected readonly newPhotoUrl = signal('');
  /** Changes the picture address after a replacement, so the browser loads the new one. */
  private readonly photoRevision = signal(0);
  protected readonly creating = signal(false);
  protected newText = '';

  ngOnDestroy(): void { URL.revokeObjectURL(this.newPhotoUrl()); }

  protected pickNewPhoto(file: File | null): void {
    URL.revokeObjectURL(this.newPhotoUrl());
    this.newPhoto.set(file);
    this.newPhotoUrl.set(file ? URL.createObjectURL(file) : '');
  }

  protected photoUrl(post: PhotoPost): string {
    return `${this.api}/${this.base.enc(post.id)}/photo?brand_id=${this.base.enc(this.brandId)}&v=${this.photoRevision()}`;
  }

  private upload(path: string, fields: Record<string, string | File>): Promise<{ id: string }> {
    const body = new FormData();
    body.append('brand_id', this.brandId);
    for (const [name, value] of Object.entries(fields)) body.append(name, value);
    return firstValueFrom(this.http.post<{ id: string }>(this.api + path, body, {
      headers: this.base.headers().delete('Content-Type'),
    }).pipe(catchError(this.base.handleError)));
  }

  /** The draft is saved first, so a refused plan never loses the text and the photo. */
  protected createPost(plan: boolean): void {
    const photo = this.newPhoto();
    const instant = this.scheduleInstant();
    const channelIds = [...this.selectedChannels()];
    if (!photo || !this.newText.trim() || (plan && (!instant || !channelIds.length))) return;
    void this.run(async () => {
      const { id } = await this.upload('', { text: this.newText, photo });
      try {
        if (plan) {
          if (this.approvalRequired) await this.send('/approve', { ids: [id] });
          await this.send('/schedule', { ids: [id], scheduled_at: instant, channel_ids: channelIds });
        }
        this.newText = '';
        this.pickNewPhoto(null);
        this.notice.set(plan ? 'План збережено' : 'Чернетку збережено');
      } finally {
        await this.reload();
      }
    });
  }

  protected canReplacePhoto(post: PhotoPost): boolean {
    return post.state === 'draft';
  }

  protected replacePhoto(post: PhotoPost, input: HTMLInputElement): void {
    const photo = input.files?.[0];
    input.value = '';
    if (!photo) return;
    void this.run(async () => {
      await this.upload('/' + this.base.enc(post.id) + '/photo', { photo });
      this.photoRevision.update(value => value + 1);
      this.notice.set('Фото замінено');
      await this.reload();
    });
  }

  protected canSchedule(post: PhotoPost): boolean {
    return this.schedulingAvailable() && ['draft', 'approved', 'scheduled', 'pending'].includes(post.state);
  }

  protected toggle(id: string, checked: boolean, type: 'posts' | 'channels'): void {
    const signalValue = type === 'posts' ? this.selected : this.selectedChannels;
    signalValue.update(ids => {
      const result = new Set(ids);
      if (checked) result.add(id); else result.delete(id);
      return result;
    });
  }

  protected selectDrafts(): void {
    this.selected.set(new Set(this.posts().filter(post => post.state === 'draft' || post.state === 'approved').map(post => post.id)));
  }

  // datetime-local supplies wall-clock time, not UTC. Reject DST gaps instead of
  // silently scheduling at a normalized time. The submitted instant is shown in UTC.
  protected scheduleInstant(): string {
    if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(this.scheduledLocal)) return '';
    const date = new Date(this.scheduledLocal);
    if (!Number.isFinite(date.getTime())) return '';
    const pad = (part: number) => String(part).padStart(2, '0');
    const actual = [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join('-')
      + 'T' + pad(date.getHours()) + ':' + pad(date.getMinutes());
    return actual === this.scheduledLocal ? date.toISOString() : '';
  }

  protected schedule(): void {
    if (!this.schedulingAvailable()) return;
    const instant = this.scheduleInstant();
    const ids = [...this.selected()];
    const channelIds = [...this.selectedChannels()];
    if (!instant || !ids.length || !channelIds.length) return;
    this.mutate('/schedule', { ids, scheduled_at: instant, channel_ids: channelIds }, 'План збережено');
  }

  protected cancel(post: PhotoPost): void {
    this.mutate('/' + this.base.enc(post.id) + '/cancel', {}, 'План скасовано');
  }

  protected retry(post: PhotoPost, outcome: Outcome): void {
    if (outcome.status.toLowerCase() !== 'failed') return;
    this.mutate('/' + this.base.enc(post.id) + '/retry', { channel_id: outcome.id }, 'Повтор заплановано');
  }

  protected approve(post: PhotoPost): void {
    this.mutate('/approve', { ids: [post.id] }, 'Допис погоджено');
  }

  protected get approvalRequired(): boolean {
    return this.brands().find(brand => brand.id === this.brandId)?.publication_policy === 'approval_required';
  }

  protected previewUrl(row: PreviewRow): string | undefined {
    if (/^[A-Za-z0-9+/=]+$/.test(row.thumbnail_base64 ?? '')) {
      return "data:image/jpeg;base64," + row.thumbnail_base64;
    }
    return undefined;
  }

  protected safeReceiptUrl(value?: string): string | undefined {
    if (!value) return undefined;
    try {
      const url = new URL(value);
      return url.protocol === 'https:' ? url.href : undefined;
    } catch {
      return undefined;
    }
  }

  private mutate(path: string, payload: object, message: string): void {
    if (!this.brandId) return;
    void this.run(async () => {
      await this.send(path, payload);
      this.notice.set(message);
      await this.reload();
    });
  }

  private send(path: string, payload: object): Promise<unknown> {
    return firstValueFrom(this.http.post(this.api + path, { brand_id: this.brandId, ...payload },
      { headers: this.base.headers() }).pipe(catchError(this.base.handleError)));
  }
}
