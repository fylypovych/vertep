import { AfterViewInit, Component, ElementRef, OnInit, inject, signal } from '@angular/core';
import { ActivatedRoute } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { SettingsApiService } from '../../core/api/settings.api';
import { TPipe } from '../../core/i18n/t.pipe';
import { PolicyService } from '../../core/services/policy.service';

const CHUNK_BYTES = 8 * 1024 * 1024;

@Component({
  selector: 'app-comfyui-checkpoint',
  standalone: true,
  imports: [TPipe],
  template: `
    <div class="mt-3 pt-3 border-t border-slate-200 space-y-2 text-sm" id="comfyui-checkpoint" data-testid="comfyui-checkpoint">
      <h5 class="font-medium">{{ 'Модель ComfyUI на CORE' | t }}</h5>
      @if (status(); as model) {
        @if (model.installed) {
          <p class="text-emerald-700">{{ 'Модель встановлено. Готовність підтверджує самоперевірка вузла.' | t }}</p>
        } @else if (model.available) {
          <label class="block" for="comfyui-checkpoint-file">{{ 'Виберіть сумісний файл .safetensors' | t }}</label>
          <input type="file" id="comfyui-checkpoint-file" accept=".safetensors" class="block w-full text-xs"
                 [disabled]="uploading() || !policy.can('pull_model').allowed" (change)="choose($event)">
          <button type="button" class="px-3 py-1 bg-emerald-600 text-white rounded disabled:opacity-50"
                  [disabled]="!selected() || uploading() || !policy.can('pull_model').allowed" (click)="upload()">
            {{ 'Завантажити модель ComfyUI' | t }}
          </button>
          @if (uploading()) {
            <progress class="w-full" [value]="progress()" max="100" [attr.aria-label]="'Завантаження...' | t"></progress>
            <p aria-live="polite">{{ progress() }}%</p>
          }
        } @else {
          <p class="text-slate-500">{{ 'Завантаження доступне для локального ComfyUI на CORE.' | t }}</p>
        }
        @if (model.filename) { <p class="text-xs text-slate-500">{{ model.filename }}</p> }
      }
      @if (error()) {
        <p role="alert" class="text-red-700">{{ error() | t }}</p>
      }
    </div>
  `,
})
export class ComfyuiCheckpointComponent implements OnInit, AfterViewInit {
  private readonly api = inject(SettingsApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly element = inject<ElementRef<HTMLElement>>(ElementRef);
  readonly policy = inject(PolicyService);
  readonly status = signal<{ available: boolean; installed: boolean; filename: string | null } | null>(null);
  readonly selected = signal<File | null>(null);
  readonly error = signal('');
  readonly uploading = signal(false);
  readonly progress = signal(0);

  ngOnInit(): void {
    this.api.comfyuiCheckpoint().subscribe({
      next: value => this.status.set(value),
      error: () => this.error.set('Не вдалося перевірити модель ComfyUI.'),
    });
  }

  ngAfterViewInit(): void {
    if (this.route.snapshot.fragment === 'comfyui-checkpoint') this.element.nativeElement.scrollIntoView();
  }

  choose(event: Event): void {
    const file = (event.target as HTMLInputElement).files?.[0];
    const valid = !!file?.size && file.name.toLowerCase().endsWith('.safetensors');
    this.selected.set(valid ? file : null);
    this.error.set(file && !valid ? 'Виберіть сумісний файл .safetensors' : '');
  }

  async upload(): Promise<void> {
    const file = this.selected();
    if (!file || this.uploading() || !this.policy.can('pull_model').allowed) return;
    this.uploading.set(true);
    this.error.set('');
    this.progress.set(0);
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    try {
      for (let offset = 0; offset < file.size; offset += CHUNK_BYTES) {
        const end = Math.min(file.size, offset + CHUNK_BYTES);
        const result = await firstValueFrom(this.api.uploadComfyuiChunk(file.slice(offset, end), id, offset, file.size));
        this.progress.set(Math.floor(result.received * 100 / file.size));
        if (result.installed) {
          this.status.update(value => value ? { ...value, installed: true } : value);
          this.selected.set(null);
        }
      }
    } catch (error) {
      this.error.set(error instanceof Error ? error.message : 'Не вдалося завантажити модель ComfyUI.');
    } finally {
      this.uploading.set(false);
    }
  }
}
