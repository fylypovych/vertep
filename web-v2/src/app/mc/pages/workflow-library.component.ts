import { Component, OnDestroy, OnInit, inject, signal, output } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ResourcesApiService } from '../../core/api/resources.api';
import { TPipe } from '../../core/i18n/t.pipe';

@Component({
  selector: 'app-workflow-library',
  standalone: true,
  imports: [CommonModule, FormsModule, TPipe],
  template: `
  <div class="fixed inset-0 bg-black/50 flex items-center justify-center z-50" data-testid="workflow-library">
    <section class="rounded-xl border border-border bg-card p-5 w-full max-w-5xl mx-4 max-h-[90vh] overflow-y-auto space-y-4">
      <header class="flex justify-between"><h2 class="text-lg font-semibold">{{ 'Створити з бібліотеки ComfyUI' | t }}</h2>
      <button (click)="closed.emit()" class="text-primary">{{ 'Закрити' | t }}</button></header>
      @if (error()) { <p class="text-destructive" role="alert">{{ error() | t }}</p> }
      @if (!details()) {
        <div class="flex gap-2">
          <input [(ngModel)]="query" placeholder="{{ 'Пошук' | t }}" data-testid="workflow-library-search" class="rounded border border-border bg-card p-2 flex-1">
          <select [(ngModel)]="category" class="rounded border border-border bg-card p-2">
            <option value="">{{ 'Усі' | t }}</option><option value="image">{{ 'Зображення' | t }}</option><option value="video">{{ 'Відео' | t }}</option>
          </select>
        </div>
        <div class="grid grid-cols-2 md:grid-cols-3 gap-3">
          @for (entry of filtered(); track entry.id) {
            <button type="button" class="rounded-lg border border-border p-3 text-left" data-testid="workflow-library-card" (click)="choose(entry)">
              @if (entry.media_subtype === 'webm' || entry.media_subtype === 'mp4') {
                <video [src]="entry.thumbnail" class="w-full h-28 object-cover" muted></video>
              } @else {
                <img [src]="entry.thumbnail" class="w-full h-28 object-cover" alt="" loading="lazy">
              }
              <h3 class="font-semibold">{{ entry.title }}</h3>
              <p class="text-xs text-muted-foreground">{{ entry.description }}</p>
              @if (!entry.supported) { <span class="text-destructive">{{ 'Ще не підтримується' | t }}</span> }
            </button>
          }
        </div>
      } @else if (details(); as info) {
        <button class="text-primary" (click)="details.set(null)">{{ 'Назад' | t }}</button>
        <h3 class="font-semibold">{{ info.entry.title }}</h3>
        <p>{{ 'Ліцензія' | t }}: {{ info.entry.license || ('Невідомо' | t) }} · VRAM: {{ info.entry.min_vram_mb || ('Невідомо' | t) }}</p>
        <div class="rounded border border-border p-3 text-sm" data-testid="workflow-model-files">
          <p>{{ 'Вільне місце' | t }}: {{ bytes(info.models.free_bytes) }} · {{ 'Потрібно' | t }}: {{ bytes(info.models.missing_bytes) }}</p>
          @for (file of info.models.files; track file.directory + '/' + file.name) {
            <div class="flex flex-wrap gap-2 py-1 border-b border-border">
              <span>{{ file.directory }}/{{ file.name }}</span><span>{{ bytes(file.size) }}</span><strong>{{ stateLabel(file.state) | t }}</strong>
              @if (file.access_error) { <span class="text-destructive">{{ file.access_error }}</span> }
            </div>
          }
          @if (!allReady()) {
            <button (click)="download()" [disabled]="downloading()" data-testid="workflow-library-download" class="px-3 py-2 bg-primary text-primary-foreground rounded">{{ 'Завантажити моделі' | t }}</button>
            @if (downloading()) {
              <button (click)="cancel()" class="text-destructive ml-2">{{ 'Скасувати' | t }}</button>
            }
            <span class="ml-2">{{ stateLabel(downloadState()?.status) | t }} {{ bytes(downloadState()?.downloaded_bytes) }} {{ downloadState()?.error }}</span>
          }
        </div>
        <div class="grid grid-cols-2 gap-3">
          <label>{{ 'Назва' | t }}<input [(ngModel)]="name" class="w-full p-2 border border-border rounded" data-testid="workflow-library-name"></label>
          <label>{{ 'Опис сцени' | t }}
            <select [(ngModel)]="textIndex" class="w-full p-2 border border-border rounded">
              <option [ngValue]="-1">{{ 'Оберіть поле' | t }}</option>
              @for (candidate of info.inputs.text; track $index; let i = $index) {
                <option [ngValue]="i">{{ preview(info, candidate) }}</option>
              }
            </select>
          </label>
          @if (info.inputs.image.length) {
            <label>{{ 'Вхідна картинка' | t }}
              <select [(ngModel)]="imageIndex" class="w-full p-2 border border-border rounded">
                <option [ngValue]="-1">{{ 'Не використовувати' | t }}</option>
                @for (candidate of info.inputs.image; track $index; let i = $index) {
                  <option [ngValue]="i">{{ preview(info, candidate) }}</option>
                }
              </select>
            </label>
          } @else { <p>{{ 'Шаблон не підтримує референс' | t }}</p> }
          @for (field of settings; track field.node_id + ':' + field.input) {
            <label>{{ field.input }} · {{ field.node_id }}
              @if (field.number) { <input type="number" [(ngModel)]="field.value" class="w-full p-2 border border-border rounded"> }
              @else { <input [(ngModel)]="field.value" class="w-full p-2 border border-border rounded"> }
            </label>
          }
          <label><input type="checkbox" [(ngModel)]="translate"> {{ 'Перекладати опис англійською' | t }}</label>
        </div>
        <button data-testid="workflow-library-save" [disabled]="!allReady() || textIndex < 0 || (info.entry.mode === 'image_video' && imageIndex < 0) || saving()" (click)="save()" class="px-3 py-2 bg-primary rounded text-primary-foreground disabled:opacity-50">{{ 'Зберегти' | t }}</button>
      }
    </section>
  </div>`,
})
export class WorkflowLibraryComponent implements OnInit, OnDestroy {
  private api = inject(ResourcesApiService);
  closed = output<void>();
  saved = output<void>();
  entries = signal<any[]>([]);
  details = signal<any>(null);
  error = signal('');
  downloadState = signal<any>(null);
  saving = signal(false);
  query = '';
  category = '';
  name = '';
  textIndex = -1;
  imageIndex = -1;
  translate = true;
  settings: {node_id:string; input:string; value:any; number:boolean}[] = [];
  timer?: ReturnType<typeof setTimeout>;
  private alive = true;
  ngOnInit() { this.api.workflowLibrary().subscribe({next: rows => this.entries.set(rows), error: err => this.error.set(err.message)}); }
  ngOnDestroy() { this.alive = false; if (this.timer) clearTimeout(this.timer); }
  filtered() {
    const query = this.query.toLowerCase();
    return this.entries().filter(entry => (!this.category || entry.kind === this.category)
      && (entry.title + ' ' + entry.description + ' ' + entry.tags.join(' ')).toLowerCase().includes(query));
  }
  bytes(value: number | null | undefined) { return value == null ? '—' : (value / 1024**3).toFixed(2) + ' GB'; }
  choose(entry: any) {
    this.error.set('');
    if (!entry.supported) { this.error.set('Шаблон ще не підтримується'); return; }
    this.api.workflowLibraryDetails(entry.id).subscribe({
      next: value => {
        this.details.set(value); this.name = entry.id + '.json';
        this.textIndex = value.inputs.text.length === 1 ? 0 : -1;
        this.imageIndex = value.entry.mode === 'image_video' && value.inputs.image.length === 1 ? 0 : -1;
        this.settings = [];
        for (const [node_id, node] of Object.entries(value.workflow) as [string, any][]) {
          for (const [input, field] of Object.entries(node.inputs)) {
            if (['width','height','steps','seed','noise_seed','style','aspect_ratio'].includes(input) && ['number','string'].includes(typeof field)) {
              this.settings.push({node_id, input, value:field, number:typeof field === 'number'});
            }
          }
        }
        this.pollDownload(entry.id, false);
      },
      error: err => this.error.set(err.message),
    });
  }
  stateLabel(state?: string) {
    return ({ready: 'Готово', missing: 'Не завантажено', conflict: 'Файл неповний', queued: 'У черзі',
      downloading: 'Завантажується', failed: 'Помилка', cancelled: 'Скасовано'} as Record<string, string>)[state || ''] || '';
  }
  /** The template's own value tells the fields apart better than a node number. */
  preview(info: any, candidate: {node_id: string; input: string}) {
    const value = String(info.workflow?.[candidate.node_id]?.inputs?.[candidate.input] ?? '').trim();
    return value ? value.slice(0, 80) : candidate.node_id + ' · ' + candidate.input;
  }
  allReady() { return this.details()?.models.files.every((file: any) => file.state === 'ready') === true; }
  downloading() { return ['queued','downloading'].includes(this.downloadState()?.status); }
  download() {
    const id = this.details().entry.id;
    this.error.set('');
    this.api.workflowLibraryDownload(id).subscribe({next: state => {this.downloadState.set(state);this.pollDownload(id, true);}, error: err => this.error.set(err.message)});
  }
  cancel() { this.api.workflowLibraryCancel(this.details().entry.id).subscribe({next: state => this.downloadState.set(state), error: err => this.error.set(err.message)}); }
  pollDownload(id: string, refresh: boolean) {
    if (!this.alive || this.details()?.entry.id !== id) return;
    this.api.workflowLibraryDownloadStatus(id).subscribe({
      next: state => {
        if (!this.alive || this.details()?.entry.id !== id) return;
        this.downloadState.set(state);
        if (this.downloading()) this.timer = setTimeout(() => this.pollDownload(id, true), 1000);
        else if (refresh) this.api.workflowLibraryDetails(id).subscribe({next: info => this.details.set(info), error: err => this.error.set(err.message)});
      },
      error: err => this.error.set(err.message),
    });
  }
  save() {
    const info = this.details();
    this.saving.set(true); this.error.set('');
    this.api.workflowLibrarySave(info.entry.id, {name:this.name, text_input:info.inputs.text[this.textIndex],
      image_input:info.inputs.image[this.imageIndex], translate_to_english:this.translate,
      settings:this.settings.map(({node_id,input,value}) => ({node_id,input,value}))}).subscribe({
      next: () => {this.saving.set(false);this.saved.emit();this.closed.emit();},
      error: err => {this.saving.set(false);this.error.set(err.message);},
    });
  }
}
