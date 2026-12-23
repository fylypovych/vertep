import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { AfterViewInit, Component, Directive, ElementRef, OnInit, inject, signal } from '@angular/core';
import { ActivatedRoute } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { ComfyuiCheckpoints, SettingsApiService } from '../../core/api/settings.api';
import { TPipe } from '../../core/i18n/t.pipe';
import { PolicyService } from '../../core/services/policy.service';

const CHUNK_BYTES = 8 * 1024 * 1024;

@Directive()
export abstract class ComfyuiCheckpointController implements OnInit, AfterViewInit {
  private readonly api = inject(SettingsApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly element = inject<ElementRef<HTMLElement>>(ElementRef);
  readonly policy = inject(PolicyService);
  readonly status = signal<ComfyuiCheckpoints | null>(null);
  readonly saving = signal(false);
  readonly selected = signal<File | null>(null);
  readonly error = signal('');
  readonly uploading = signal(false);
  readonly progress = signal(0);

  ngOnInit(): void {
    this.load();
  }

  private load(): void {
    this.api.comfyuiCheckpoint().subscribe({
      next: value => this.status.set(value),
      error: () => this.error.set('Не вдалося перевірити модель ComfyUI.'),
    });
  }

  ngAfterViewInit(): void {
    if (this.route.snapshot.fragment === 'comfyui-checkpoint') this.element.nativeElement.scrollIntoView();
  }

  select(name: string): void {
    if (!name) return;
    this.saving.set(true);
    this.error.set('');
    this.api.selectComfyuiCheckpoint(name).subscribe({
      next: () => { this.saving.set(false); this.load(); },
      error: () => { this.saving.set(false); this.error.set('Не вдалося вибрати модель ComfyUI.'); this.load(); },
    });
  }

  choose(event: Event): void {
    const file = (event.target as HTMLInputElement).files?.[0];
    const valid = !!file?.size && /^[A-Za-z0-9][A-Za-z0-9._-]*\.safetensors$/.test(file.name);
    this.selected.set(valid ? file : null);
    this.error.set(file && !valid ? 'Виберіть файл .safetensors з назвою лише з латинських літер, цифр, «.», «_» або «-».' : '');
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
        const result = await firstValueFrom(this.api.uploadComfyuiChunk(file.slice(offset, end), id, offset, file.size, file.name));
        this.progress.set(Math.floor(result.received * 100 / file.size));
        if (result.installed) {
          this.selected.set(null);
          this.load();  // the uploaded file becomes the active model
        }
      }
    } catch (error) {
      this.error.set(error instanceof Error ? error.message : 'Не вдалося завантажити модель ComfyUI.');
    } finally {
      this.uploading.set(false);
    }
  }
}

@Component({
  selector: 'app-comfyui-checkpoint',
  standalone: true,
  imports: [TPipe],
  template: `
    <div class="mt-3 pt-3 border-t border-slate-200 space-y-2 text-sm" id="comfyui-checkpoint" data-testid="comfyui-checkpoint">
      <h5 class="font-medium">{{ 'Модель ComfyUI на CORE' | t }}</h5>
      @if (status(); as model) {
        @if (model.available) {
          @if (model.models?.length) {
            <label class="block" for="comfyui-checkpoint-select">{{ 'Активна модель' | t }}</label>
            <select id="comfyui-checkpoint-select" class="block w-full border rounded px-2 py-1" data-testid="comfyui-checkpoint-select"
                    [disabled]="saving() || uploading() || !policy.can('pull_model').allowed"
                    (change)="select($any($event.target).value)">
              @if (!model.installed) { <option value="" disabled selected>{{ 'Виберіть модель' | t }}</option> }
              @for (name of model.models; track name) { <option [value]="name" [selected]="model.installed && name === model.filename">{{ name }}</option> }
            </select>
          } @else {
            <p class="text-slate-500">{{ 'У /vertep_share/ai/models/comfyui/checkpoints ще немає моделей.' | t }}</p>
          }
          <label class="block" for="comfyui-checkpoint-file">{{ 'Завантажити з комп’ютера (.safetensors) у /vertep_share/ai/models' | t }}</label>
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
      }
      @if (error()) {
        <p role="alert" class="text-red-700">{{ error() | t }}</p>
      }
    </div>
  `,
})
export class ComfyuiCheckpointComponent extends ComfyuiCheckpointController {}

@Component({
  selector: 'app-mc-comfyui-checkpoint',
  standalone: true,
  host: { 'data-settings-layout': 'mc' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe],
  templateUrl: '../../mc/settings/comfyui-checkpoint.component.html',
})
export class McComfyuiCheckpointComponent extends ComfyuiCheckpointController {}
