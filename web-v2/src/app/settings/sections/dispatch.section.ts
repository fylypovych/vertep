import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { Component, Directive, Input, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { SettingsApiService, DispatchPolicy } from '../../core/api/settings.api';
import { WorkersApiService } from '../../core/api/workers.api';
import { Worker } from '../../core/models';
import { PolicyService } from '../../core/services/policy.service';
import { ToastService } from '../../core/services/toast.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

const KNOWN_CAPABILITIES = [
  'text_generation', 'speech_synthesis', 'image_generation', 'image_upscale',
  'controlnet', 'inpainting', 'video_generation', 'video_assembly',
  'speech_recognition', 'lora_training', 'avatar_lipsync', 'publishing',
  'backup', 'snapshot', 'archive', 'metrics', 'logs', 'alerting',
];

@Directive()
export abstract class DispatchSectionController implements OnInit {
  @Input() part: 'all' | 'policy' | 'bindings' = 'all';
  private readonly settingsApi = inject(SettingsApiService);
  private readonly workersApi = inject(WorkersApiService);
  private readonly policy = inject(PolicyService);
  private readonly toast = inject(ToastService);

  readonly knownCapabilities = KNOWN_CAPABILITIES;
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);
  readonly saving = signal(false);
  readonly nodes = signal<Worker[]>([]);
  readonly capabilityNodes = signal<Record<string, string[]>>({});

  turnTimeout = 45;
  requireSelfTest = false;
  allowCoreExecution = true;

  draftCapability = KNOWN_CAPABILITIES[0];
  draftSelectedNodes: string[] = [];
  draftManualNodes = '';

  readonly canEdit = computed(() => this.policy.can('update_settings').allowed);

  readonly bindingEntries = computed(() =>
    Object.entries(this.capabilityNodes())
      .filter(([, list]) => list.length > 0)
      .map(([capability, list]) => ({ capability, nodes: list })),
  );

  ngOnInit(): void {
    this.load();
    this.workersApi.nodes().subscribe({
      next: (list) => this.nodes.set((list || []).filter(n => !n.revoked_at)),
      error: () => {},
    });
  }

  load(): void {
    this.loading.set(true);
    this.error.set(null);
    this.settingsApi.dispatchSettings().subscribe({
      next: (cfg: DispatchPolicy) => {
        this.turnTimeout = cfg.worker_turn_timeout_seconds ?? 45;
        this.requireSelfTest = !!cfg.require_self_test;
        this.allowCoreExecution = cfg.allow_core_worker_execution !== false;
        this.capabilityNodes.set(cfg.capability_nodes || {});
        this.syncDraftFromCurrent();
        this.loading.set(false);
      },
      error: (err) => {
        this.error.set(err?.error?.detail || err?.message || 'Не вдалося завантажити політику розподілу');
        this.loading.set(false);
      },
    });
  }

  private syncDraftFromCurrent(): void {
    const existing = this.capabilityNodes()[this.draftCapability] || [];
    const knownIds = new Set(this.nodes().map(n => n.node_id));
    this.draftSelectedNodes = existing.filter(id => knownIds.has(id));
    this.draftManualNodes = existing.filter(id => !knownIds.has(id)).join(', ');
  }

  onDraftCapabilityChange(cap: string): void {
    this.draftCapability = cap;
    this.syncDraftFromCurrent();
  }

  editBinding(capability: string, nodes: string[]): void {
    this.draftCapability = capability;
    const knownIds = new Set(this.nodes().map(n => n.node_id));
    this.draftSelectedNodes = nodes.filter(id => knownIds.has(id));
    this.draftManualNodes = nodes.filter(id => !knownIds.has(id)).join(', ');
  }

  removeBinding(capability: string): void {
    const next = { ...this.capabilityNodes() };
    delete next[capability];
    this.capabilityNodes.set(next);
  }

  toggleDraftNode(nodeId: string, event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    this.draftSelectedNodes = checked
      ? [...new Set([...this.draftSelectedNodes, nodeId])]
      : this.draftSelectedNodes.filter(id => id !== nodeId);
  }

  private mergedDraftNodes(): string[] {
    const manual = this.draftManualNodes.split(',').map(s => s.trim()).filter(Boolean);
    return [...new Set([...this.draftSelectedNodes, ...manual])].sort();
  }

  draftHasNodes(): boolean {
    return this.mergedDraftNodes().length > 0;
  }

  applyBinding(): void {
    const merged = this.mergedDraftNodes();
    if (!this.draftCapability || !merged.length) return;
    this.capabilityNodes.update(current => ({ ...current, [this.draftCapability]: merged }));
    this.draftManualNodes = '';
  }

  savePolicy(): void {
    if (!this.canEdit() || this.saving()) return;
    this.saving.set(true);
    this.settingsApi.saveDispatchPolicy({
      worker_turn_timeout_seconds: Number(this.turnTimeout),
      require_self_test: this.requireSelfTest,
      allow_core_worker_execution: this.allowCoreExecution,
      capability_nodes: this.capabilityNodes(),
    }).subscribe({
      next: (saved) => {
        this.saving.set(false);
        this.turnTimeout = saved.worker_turn_timeout_seconds;
        this.requireSelfTest = saved.require_self_test;
        this.allowCoreExecution = saved.allow_core_worker_execution;
        this.capabilityNodes.set(saved.capability_nodes || {});
        this.toast.show('Політику розподілу збережено', 'success');
      },
      error: (err) => {
        this.saving.set(false);
        this.toast.show(err?.error?.detail || err?.message || 'Помилка збереження політики', 'error');
      },
    });
  }
}

@Component({
  selector: 'app-settings-dispatch',
  standalone: true,
  imports: [CommonModule, FormsModule, TPipe, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="mc-settings-surface bg-white rounded-xl border border-slate-200 p-5 space-y-5" data-testid="settings-dispatch">
      <div>
        <h3 class="text-lg font-semibold mb-1">{{ (part === 'bindings' ? 'Прив’язка capabilities до вузлів' : 'Політика розподілу задач') | t }}</h3>
        <p *ngIf="part === 'all'" class="text-sm text-slate-500">{{ 'Черговість вузлів, обов’язкова самодіагностика, виконання на CORE та прив’язка можливостей до конкретних вузлів.' | t }}</p>
      </div>

      <app-loading-state *ngIf="loading()" />
      <app-error-state *ngIf="error()" [message]="error()!" (retry)="load()" />

      @if (!loading() && !error()) {
        @if (part !== 'bindings') {
        <div class="mc-settings-adaptive-grid grid grid-cols-1 md:grid-cols-2 gap-4">
          <div class="mc-settings-subcard border border-slate-200 rounded-xl p-4" data-testid="turn-timeout">
            <label class="block text-sm font-semibold mb-1" for="dispatch-turn-timeout">{{ 'Очікування черги між однаковими вузлами, с' | t }}</label>
            <p class="text-xs text-slate-500 mb-2">{{ 'Скільки вузол чекає, поки свою задачу візьме сусід. Після цього забирає її сам.' | t }}</p>
            <input id="dispatch-turn-timeout" type="number" min="0" max="600" step="1"
                   class="w-32 px-3 py-1.5 border border-slate-200 rounded-lg text-sm"
                   [(ngModel)]="turnTimeout" [disabled]="!canEdit() || saving()">
            <p class="text-xs text-slate-400 mt-1">{{ 'Від 0 до 600 с' | t }}</p>
          </div>

          <div class="mc-settings-subcard border border-slate-200 rounded-xl p-4 space-y-3">
            <label class="flex items-start gap-2.5 text-sm text-slate-800">
              <input type="checkbox" class="mt-0.5" [(ngModel)]="requireSelfTest"
                     [disabled]="!canEdit() || saving()" data-testid="dispatch-require-self-test">
              <span>
                <span class="block font-semibold">{{ 'Вимагати пройдений self-test вузла' | t }}</span>
                <span class="block text-xs text-slate-500">{{ 'Вузол отримує задачі лише після успішної самоперевірки можливостей.' | t }}</span>
              </span>
            </label>
            <label class="flex items-start gap-2.5 text-sm text-slate-800">
              <input type="checkbox" class="mt-0.5" [(ngModel)]="allowCoreExecution"
                     [disabled]="!canEdit() || saving()" data-testid="dispatch-allow-core">
              <span>
                <span class="block font-semibold">{{ 'Дозволити виконання задач на CORE' | t }}</span>
                <span class="block text-xs text-slate-500">{{ 'Системний worker на основному вузлі CORE може брати сумісні задачі.' | t }}</span>
              </span>
            </label>
          </div>
        </div>
        }

        @if (part !== 'policy') {
        <div class="mc-settings-subcard border border-slate-200 rounded-xl p-4 space-y-3" data-testid="dispatch-capability-nodes">
          <div>
            <h4 *ngIf="part === 'all'" class="text-sm font-semibold text-slate-900">{{ 'Прив’язка capabilities до вузлів' | t }}</h4>
            <p class="text-xs text-slate-500">{{ 'Якщо для можливості задано вузли, задачу візьмуть лише вони. Порожній список означає будь-який сумісний вузол.' | t }}</p>
          </div>

          @if (bindingEntries().length) {
            <div class="space-y-2">
              @for (entry of bindingEntries(); track entry.capability) {
                <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-sm"
                     [attr.data-testid]="'dispatch-binding-' + entry.capability">
                  <div>
                    <span class="font-mono font-medium text-slate-900">{{ entry.capability }}</span>
                    <span class="mx-2 text-slate-400">→</span>
                    <span class="text-slate-700">{{ entry.nodes.join(', ') }}</span>
                  </div>
                  <div class="flex items-center gap-2">
                    <button type="button" class="text-xs text-blue-700 hover:underline disabled:opacity-50"
                            [disabled]="!canEdit() || saving()" (click)="editBinding(entry.capability, entry.nodes)">
                      {{ 'Редагувати' | t }}
                    </button>
                    <button type="button" class="text-xs text-red-700 hover:underline disabled:opacity-50"
                            [disabled]="!canEdit() || saving()" (click)="removeBinding(entry.capability)">
                      {{ 'Видалити' | t }}
                    </button>
                  </div>
                </div>
              }
            </div>
          } @else {
            <p class="text-sm text-slate-500">{{ 'Прив’язок ще немає — усі capabilities розподіляються автоматично.' | t }}</p>
          }

          <div class="border-t border-slate-100 pt-3 space-y-2">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <label class="block text-xs text-slate-600">
                <span class="block font-medium mb-1">{{ 'Можливість (capability)' | t }}</span>
                <select [(ngModel)]="draftCapability" (ngModelChange)="onDraftCapabilityChange($event)"
                        [disabled]="!canEdit() || saving()"
                        class="w-full border border-slate-200 rounded-lg px-3 py-1.5 text-sm" data-testid="dispatch-cap-select">
                  @for (cap of knownCapabilities; track cap) {
                    <option [value]="cap">{{ cap }}</option>
                  }
                </select>
              </label>
              <label class="block text-xs text-slate-600">
                <span class="block font-medium mb-1">{{ 'Вузли (через кому, додатково до вибраних)' | t }}</span>
                <input type="text" [(ngModel)]="draftManualNodes" [disabled]="!canEdit() || saving()"
                       placeholder="node-1, node-2"
                       class="w-full border border-slate-200 rounded-lg px-3 py-1.5 text-sm" data-testid="dispatch-cap-manual-nodes">
              </label>
            </div>
            @if (nodes().length) {
              <div class="flex flex-wrap gap-3 text-sm pt-1">
                @for (node of nodes(); track node.node_id) {
                  <label class="inline-flex items-center gap-1.5">
                    <input type="checkbox" [checked]="draftSelectedNodes.includes(node.node_id)"
                           [disabled]="!canEdit() || saving()"
                           (change)="toggleDraftNode(node.node_id, $event)">
                    <span>{{ node.node_name || node.node_id }}</span>
                  </label>
                }
              </div>
            }
            <div>
              <button type="button" (click)="applyBinding()"
                      [disabled]="!canEdit() || saving() || !draftHasNodes()"
                      class="px-3 py-1.5 border border-slate-200 rounded-lg text-sm hover:bg-slate-50 disabled:opacity-50"
                      data-testid="dispatch-binding-apply">
                {{ 'Додати або оновити прив’язку' | t }}
              </button>
            </div>
          </div>
        </div>
        }

        <div class="flex items-center gap-3">
          <button type="button" (click)="savePolicy()"
                  [disabled]="!canEdit() || saving()"
                  class="px-4 py-2 bg-emerald-600 text-white rounded-lg text-sm hover:bg-emerald-700 disabled:opacity-50"
                  data-testid="dispatch-policy-save">
            {{ (saving() ? 'Збереження...' : 'Зберегти політику розподілу') | t }}
          </button>
        </div>
      }
    </div>
  `,
})
export class DispatchSectionComponent extends DispatchSectionController {}

@Component({
  selector: 'app-mc-settings-dispatch',
  standalone: true,
  host: { 'data-settings-layout': 'mc' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [CommonModule, FormsModule, TPipe, LoadingStateComponent, ErrorStateComponent],
  templateUrl: '../../mc/settings/dispatch.component.html',
})
export class McDispatchSectionComponent extends DispatchSectionController {}
