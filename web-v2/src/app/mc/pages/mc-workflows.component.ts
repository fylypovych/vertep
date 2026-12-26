import { TPipe } from '../../core/i18n/t.pipe';
import { Component, computed, signal, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

import { Workflow } from '../../core/models';
import { WorkflowsController } from '../../workflows/workflows.controller';

@Component({
  selector: 'app-mc-workflows',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterModule, LoadingStateComponent, ErrorStateComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="panel-page space-y-3" data-testid="workflows-page">
      <div class="panel-page-heading flex items-center justify-between">
        <h2 class="text-base font-semibold text-foreground">{{ 'Шаблони обробки' | t }}</h2>
        <button (click)="openEditor()" data-testid="create-workflow-button" [disabled]="!canCreateWorkflow" [title]="(createWorkflowReason || 'Новий сценарій') | t"
                class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">
          {{ 'Новий сценарій' | t }}
        </button>
      </div>

      <nav class="flex flex-wrap gap-2 rounded-xl border border-border bg-card p-3" [attr.aria-label]="'Категорії' | t">
        <button type="button" class="rounded-lg border border-border px-3 py-2 text-sm" [class.bg-primary]="kindFilter() === ''" [class.text-primary-foreground]="kindFilter() === ''" [attr.aria-pressed]="kindFilter() === ''" (click)="kindFilter.set('')">{{ 'Усі' | t }} · {{ workflows().length }}</button>
        @for (kind of kinds(); track kind) {
          <button type="button" class="rounded-lg border border-border px-3 py-2 text-sm" [class.bg-primary]="kindFilter() === kind" [class.text-primary-foreground]="kindFilter() === kind" [attr.aria-pressed]="kindFilter() === kind" (click)="kindFilter.set(kind)">{{ kindLabel(kind) | t }}</button>
        }
      </nav>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadWorkflows()" />
      } @else if (visibleWorkflows().length === 0) {
        <div class="text-center text-muted-foreground py-10" data-testid="workflows-empty">{{ 'Шаблонів обробки не знайдено' | t }}</div>
      } @else {
        <div class="panel-page-table rounded-xl border border-border bg-card overflow-x-auto">
          <table class="w-full text-sm text-left" data-testid="workflows-table">
            <thead class="text-xs text-muted-foreground uppercase bg-secondary">
              <tr>
                <th class="px-4 py-3">{{ 'Тип' | t }}</th>
                <th class="px-4 py-3">{{ 'Назва' | t }}</th>
                <th class="px-4 py-3">{{ 'Стан валідації' | t }}</th>
                <th class="px-4 py-3">{{ 'Використовується' | t }}</th>
                <th class="px-4 py-3">{{ 'Дії' | t }}</th>
              </tr>
            </thead>
            <tbody>
              @for (wf of visibleWorkflows(); track wf.kind + '/' + wf.name) {
                <tr class="border-t border-border">
                  <td class="px-4 py-3">{{ wf.kind }}</td>
                  <td class="px-4 py-3 font-medium">{{ wf.name }}</td>
                  <td class="px-4 py-3">
                    @if (wf.valid === false) {
                      <span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800" data-testid="workflow-validation-status">{{ 'Невалідний' | t }}</span>
                    } @else {
                      <span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-emerald-100 text-emerald-800" data-testid="workflow-validation-status">{{ 'Валідний' | t }}</span>
                    }
                  </td>
                  <td class="px-4 py-3">
                    @if (usageMap()[wf.kind + '/' + wf.name]?.length) {
                      <span class="text-xs text-muted-foreground">
                        @for (label of usageMap()[wf.kind + '/' + wf.name]!; track label; let last = $last) {
                          {{ label | t }}{{ last ? '' : ', ' }}
                        }
                      </span>
                    } @else {
                      <span class="text-xs text-muted-foreground">—</span>
                    }
                  </td>
                  <td class="px-4 py-3 space-x-2">
                    <button (click)="editWorkflow(wf)" [disabled]="!canUpdateWorkflow" [title]="(updateWorkflowReason || 'Редагувати') | t" class="text-sm text-primary hover:underline font-medium disabled:opacity-40">{{ 'Редагувати' | t }}</button>
                    <button (click)="viewVersions(wf)" class="text-sm text-primary hover:underline font-medium">{{ 'Історія' | t }}</button>
                    <button (click)="deleteWorkflow(wf)" [disabled]="!canDeleteWorkflow" [title]="(deleteWorkflowReason || 'Видалити') | t" class="text-sm text-destructive hover:underline font-medium disabled:opacity-40" data-testid="delete-workflow-button">{{ 'Видалити' | t }}</button>
                  </td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      }

      <!-- Editor Modal -->
      <div *ngIf="showEditor()" data-testid="workflow-editor-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
        <div class="bg-card rounded-xl p-4 sm:p-6 w-full max-w-4xl mx-4 max-h-[90dvh] flex flex-col min-w-0 overflow-y-auto">
          <div class="flex flex-wrap items-center justify-between mb-4 border-b border-border gap-2 pb-3">
            <h3 class="text-base font-semibold text-foreground">{{ (editingWf ? 'Редагувати' : 'Новий') | t }} {{ 'сценарій' | t }}</h3>
            <div class="flex items-center gap-2">
              <button (click)="activeTab.set('json')" [class.bg-primary]="activeTab() === 'json'" [class.text-primary-foreground]="activeTab() === 'json'" [class.bg-secondary]="activeTab() !== 'json'" class="px-3 py-1.5 rounded-lg text-xs font-medium">JSON</button>
              <button (click)="openFormTab()" [class.bg-primary]="activeTab() === 'form'" [class.text-primary-foreground]="activeTab() === 'form'" [class.bg-secondary]="activeTab() !== 'form'" class="px-3 py-1.5 rounded-lg text-xs font-medium">{{ 'Форма' | t }}</button>
              <button (click)="activeTab.set('report')" [class.bg-primary]="activeTab() === 'report'" [class.text-primary-foreground]="activeTab() === 'report'" [class.bg-secondary]="activeTab() !== 'report'" class="px-3 py-1.5 rounded-lg text-xs font-medium">{{ 'Звіт валідації' | t }}</button>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Тип' | t }}</label>
              <select [(ngModel)]="editorForm.kind" [disabled]="!!editingWf" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary text-sm">
                <option value="image">{{ 'Зображення' | t }}</option>
                <option value="video">{{ 'Відео' | t }}</option>
                <option value="character">{{ 'Персонаж' | t }}</option>
              </select>
            </div>
            <div>
              <label class="block text-sm font-medium text-foreground mb-1">{{ 'Назва' | t }}</label>
              <input [(ngModel)]="editorForm.name" data-testid="workflow-name-input" placeholder="{{ 'наприклад, demo.json' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary text-sm">
            </div>
          </div>

          <div class="flex-1 overflow-y-auto min-h-0">
            @if (activeTab() === 'json') {
              <div class="space-y-3">
                <details class="rounded-xl border border-border bg-secondary p-3" data-testid="workflow-graph">
                  <summary class="cursor-pointer font-semibold">{{ 'Схема процесу' | t }}</summary>
                  @if (workflowGraph(); as graph) {
                    <p class="text-xs text-muted-foreground mt-2">{{ 'Вузли' | t }}: {{ graph.total }} · {{ 'Зв’язки' | t }}: {{ graph.edges.length }}</p>
                    <div class="workflow-graph-scroll mt-2 rounded-lg border border-border bg-card" tabindex="0" [attr.aria-label]="'Схема процесу' | t">
                      <svg [attr.width]="graph.width" [attr.height]="graph.height" [attr.viewBox]="'0 0 ' + graph.width + ' ' + graph.height" role="img" [attr.aria-label]="'Схема процесу' | t">
                        @for (edge of graph.edges; track $index) {
                          <path [attr.d]="edge.path" fill="none" stroke="currentColor" stroke-opacity=".5" stroke-width="1.5" />
                        }
                        @for (node of graph.nodes; track node.id) {
                          <g [attr.transform]="'translate(' + node.x + ',' + node.y + ')'" class="cursor-pointer" (click)="selectNode(node.id)">
                            <rect width="156" height="58" rx="8" class="workflow-graph-node" />
                            <text x="10" y="21" fill="currentColor" font-size="12" font-weight="600">{{ node.id }}</text>
                            <text x="10" y="42" fill="currentColor" font-size="11">{{ node.kind.length > 21 ? node.kind.slice(0, 20) + '…' : node.kind }}</text>
                            <title>{{ node.id }} · {{ node.kind }}</title>
                          </g>
                        }
                      </svg>
                    </div>
                    @if (graph.total > graph.nodes.length) { <p class="text-xs text-muted-foreground">{{ 'Великі схеми показано частково. Повний вміст доступний у JSON.' | t }}</p> }
                    <div class="mt-3 flex flex-wrap gap-2" [attr.aria-label]="'Вузли' | t">
                      @for (node of graph.nodes; track node.id) {
                        <button type="button" class="rounded-md border border-border px-2 py-1 text-xs hover:border-primary" (click)="selectNode(node.id)">{{ node.id }} · {{ node.kind }}</button>
                      }
                    </div>
                    <ul class="sr-only">
                      @for (edge of graph.edges; track $index) { <li>{{ edge.from }} → {{ edge.to }} ({{ edge.input }})</li> }
                    </ul>
                  } @else {
                    <p class="text-sm text-muted-foreground mt-2">{{ 'Немає даних' | t }}</p>
                  }
                </details>
                <label class="block text-sm font-medium text-foreground mb-1">{{ 'Конфігурація (JSON)' | t }}</label>
                <textarea [(ngModel)]="editorForm.content" (ngModelChange)="onJsonChange()" rows="18" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary text-xs font-mono resize-none" spellcheck="false"></textarea>
              </div>
            } @else if (activeTab() === 'form') {
              <div class="space-y-4" data-testid="workflow-form-view">
                @if (workflowGraph(); as graph) {
                  <div class="flex flex-wrap gap-2" data-testid="workflow-node-list" [attr.aria-label]="'Вузли' | t">
                    <button type="button" class="rounded-md border border-border px-2 py-1 text-xs" [class.bg-primary]="selectedNode() === null" [class.text-primary-foreground]="selectedNode() === null" [attr.aria-pressed]="selectedNode() === null" (click)="selectNode(null)">{{ 'Усі вузли' | t }}</button>
                    @for (node of graph.nodes; track node.id) {
                      <button type="button" class="rounded-md border border-border px-2 py-1 text-xs" [class.bg-primary]="selectedNode() === node.id" [class.text-primary-foreground]="selectedNode() === node.id" [attr.aria-pressed]="selectedNode() === node.id" (click)="selectNode(node.id)">{{ node.id }} · {{ node.kind }}</button>
                    }
                  </div>
                }
                @if (visibleInputs().length > 0) {
                  <h4 class="text-sm font-semibold text-foreground">{{ 'Редаговані входи нод' | t }}</h4>
                  <div class="space-y-3">
                    @for (item of visibleInputs(); track item.node_id + '_' + item.input_name) {
                      <div class="p-3 border border-border rounded-lg bg-secondary text-xs">
                        <div class="font-semibold text-foreground">{{ 'Нода' | t }} {{ item.node_id }} ({{ item.class_type }}) — {{ item.input_name }}</div>
                        <input [(ngModel)]="item.current_value" (change)="updateJsonFromForm(item)" class="mt-1 w-full px-2 py-1 border border-border rounded text-xs">
                      </div>
                    }
                  </div>
                } @else {
                  <div class="text-muted-foreground text-sm py-6 text-center">{{ 'Немає доступних генеративних полів у формі для цього сценарію.' | t }}</div>
                }
              </div>
            } @else if (activeTab() === 'report') {
              <div class="space-y-4 text-xs" data-testid="workflow-validation-report">
                @if (validationReport()) {
                  <div class="p-3 rounded-lg border" [class.bg-accent]="validationReport()!.valid" [class.border-emerald-200]="validationReport()!.valid" [class.bg-destructive/10]="!validationReport()!.valid" [class.border-red-200]="!validationReport()!.valid">
                    <div class="font-semibold text-sm" [class.text-emerald-800]="validationReport()!.valid" [class.text-red-800]="!validationReport()!.valid">
                      {{ (validationReport()!.valid ? 'Сценарій валідний' : 'Сценарій містить помилки') | t }}
                    </div>
                  </div>
                  @if (validationReport()!.errors.length) {
                    <div>
                      <div class="font-semibold text-red-700 mb-1">{{ 'Помилки:' | t }}</div>
                      <ul class="list-disc pl-4 text-destructive space-y-1">
                        @for (err of validationReport()!.errors; track err) {
                          <li>{{ (err) | t }}</li>
                        }
                      </ul>
                    </div>
                  }
                  @if (validationReport()!.warnings.length) {
                    <div>
                      <div class="font-semibold text-warning mb-1">{{ 'Попередження:' | t }}</div>
                      <ul class="list-disc pl-4 text-primary space-y-1">
                        @for (warn of validationReport()!.warnings; track warn) {
                          <li>{{ (warn) | t }}</li>
                        }
                      </ul>
                    </div>
                  }
                  <div class="p-3 bg-secondary border border-border rounded-lg space-y-1">
                    <div><span class="font-medium">{{ 'Кількість нод:' | t }}</span> {{ validationReport()!.schema.node_count }}</div>
                    <div><span class="font-medium">{{ 'Типи нод:' | t }}</span> {{ validationReport()!.schema.node_types.join(', ') || '—' }}</div>
                    <div><span class="font-medium">{{ 'Плейсхолдери:' | t }}</span> {{ validationReport()!.schema.has_placeholders.join(', ') || '—' }}</div>
                  </div>
                } @else if (!editorForm.content.trim()) {
                  <div class="text-muted-foreground py-6 text-center">{{ 'Немає вмісту для валідації. Введіть JSON сценарію.' | t }}</div>
                } @else {
                  <div class="text-muted-foreground py-6 text-center">{{ 'Завантаження звіту валідації...' | t }}</div>
                }
              </div>
            }
          </div>

          <div class="flex flex-wrap justify-end gap-2 mt-4 pt-3 border-t border-border">
            <button type="button" (click)="onJsonChange(); activeTab.set('report')" class="px-4 py-2 border border-border rounded-lg text-sm font-medium hover:border-primary">{{ 'Валідувати' | t }}</button>
            <button (click)="closeEditor()" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Скасувати' | t }}</button>
            <button (click)="saveWorkflow()" [disabled]="saving() || !canSaveWorkflow" [title]="(saveWorkflowReason || 'Зберегти') | t" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">{{ (saving() ? 'Збереження...' : 'Зберегти') | t }}</button>
          </div>
        </div>
      </div>

      <!-- Versions Modal -->
      <div *ngIf="showVersions()" data-testid="workflow-versions-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
        <div class="bg-card rounded-xl p-6 w-full max-w-2xl mx-4 max-h-[80vh] flex flex-col">
          <h3 class="text-base font-semibold text-foreground mb-4">{{ 'Історія версій:' | t }} {{ activeVersionWf?.kind }}/{{ activeVersionWf?.name }}</h3>
          <div class="flex-1 overflow-y-auto">
            @if (versionsList().length === 0) {
              <div class="text-muted-foreground text-center py-6 text-sm">{{ 'Немає збережених попередніх версій' | t }}</div>
            } @else {
              <div class="space-y-2">
                @for (ver of versionsList(); track ver.version) {
                  <div class="p-3 border border-border rounded-lg flex items-center justify-between text-xs">
                    <div>
                      <span class="font-semibold text-foreground">{{ 'Версія' | t }} {{ ver.version }}</span>
                      <span class="text-muted-foreground ml-2">({{ ver.size_bytes }} B)</span>
                      @if (ver.archived_at) {
                        <div class="text-muted-foreground text-[11px]">{{ ver.archived_at }}</div>
                      }
                    </div>
                    <button (click)="restoreVersion(ver.version)" [disabled]="!canUpdateWorkflow" [title]="(updateWorkflowReason || 'Відновити') | t" class="px-3 py-1 bg-warning text-primary-foreground rounded hover:opacity-90 font-medium text-xs disabled:opacity-40">{{ 'Відновити' | t }}</button>
                  </div>
                }
              </div>
            }
          </div>
          <div class="flex justify-end gap-2 mt-4 pt-3 border-t border-border">
            <button (click)="showVersions.set(false)" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Закрити' | t }}</button>
          </div>
        </div>
      </div>

      <!-- Dependency Conflict Modal -->
      <div *ngIf="showConflictModal()" data-testid="workflow-conflict-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
        <div class="bg-card rounded-xl p-6 w-full max-w-lg mx-4 flex flex-col">
          <h3 class="text-base font-semibold text-red-700 mb-2">{{ 'Конфлікт видалення (409)' | t }}</h3>
          <p class="text-sm text-muted-foreground mb-4">{{ (conflictMessage()) | t }}</p>
          @if (conflictUsage()) {
            <div class="space-y-3 mb-4 text-xs">
              @if (conflictUsage()!.automatic?.length) {
                <div>
                  <div class="font-semibold text-foreground">{{ 'Автоматичний вибір CORE:' | t }}</div>
                  <ul class="list-disc pl-4 text-muted-foreground">
                    @for (auto of conflictUsage()!.automatic!; track auto.scope) {
                      <li>{{ auto.label | t }}</li>
                    }
                  </ul>
                </div>
              }
              @if (conflictUsage()!.characters.length) {
                <div>
                  <div class="font-semibold text-foreground">{{ 'Персонажі:' | t }}</div>
                  <ul class="list-disc pl-4 text-muted-foreground">
                    @for (char of conflictUsage()!.characters; track char.character_id) {
                      <li>{{ char.character_id }} {{ '(поле:' | t }} {{ char.field }})</li>
                    }
                  </ul>
                </div>
              }
              @if (conflictUsage()!.jobs.length) {
                <div>
                  <div class="font-semibold text-foreground">{{ 'Завдання:' | t }}</div>
                  <ul class="list-disc pl-4 text-muted-foreground">
                    @for (job of conflictUsage()!.jobs; track job.job_id) {
                      <li>{{ job.job_id }} {{ '(тема:' | t }} {{ job.topic }})</li>
                    }
                  </ul>
                </div>
              }
            </div>
          }
          <div class="flex justify-end gap-2 pt-3 border-t border-border">
            <button (click)="showConflictModal.set(false)" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Скасувати' | t }}</button>
            <button (click)="forceDeleteWorkflow()" [disabled]="!canDeleteWorkflow" [title]="(deleteWorkflowReason || 'Видалити примусово') | t" class="px-4 py-2 bg-red-600 text-primary-foreground rounded-lg hover:bg-red-700 text-sm font-medium disabled:opacity-40">{{ 'Видалити примусово (force)' | t }}</button>
          </div>
        </div>
      </div>

    </div>
  `,
  styles: [`
    :host { display:block; min-width:0; }
    .workflow-graph-scroll { overflow:auto; max-width:100%; max-height:340px; color: var(--color-foreground, inherit); }
    .workflow-graph-node { fill: var(--color-card, Canvas); stroke: var(--color-border, GrayText); stroke-width:1.5; }
  `],
})
export class McWorkflowsComponent extends WorkflowsController {
  readonly kindFilter = signal('');
  readonly kinds = computed(() => [...new Set(this.workflows().map(workflow => workflow.kind))].sort());
  readonly visibleWorkflows = computed(() => this.workflows().filter(workflow => !this.kindFilter() || workflow.kind === this.kindFilter()));
  readonly selectedNode = signal<string | null>(null);
  readonly visibleInputs = computed(() => (this.formSchema()?.schema?.editable_inputs || [])
    .filter(input => this.selectedNode() === null || input.node_id === this.selectedNode()));

  override openEditor(): void {
    this.selectedNode.set(null);
    super.openEditor();
  }

  override editWorkflow(wf: Workflow): void {
    this.selectedNode.set(null);
    this.formSchema.set(null);
    super.editWorkflow(wf);
  }

  selectNode(nodeId: string | null): void {
    this.selectedNode.set(nodeId);
    this.openFormTab();
  }

  override onJsonChange(): void {
    if (this.selectedNode() !== null && !this.workflowGraph()?.nodes.some(node => node.id === this.selectedNode())) this.selectedNode.set(null);
    super.onJsonChange();
  }

  private graphSource = '';
  private graphCache: ReturnType<typeof buildWorkflowGraph> = null;

  kindLabel(kind: string): string {
    return ({ image: 'Зображення', video: 'Відео', character: 'Персонаж' } as Record<string, string>)[kind] || kind;
  }

  workflowGraph() {
    if (this.graphSource !== this.editorForm.content) {
      this.graphSource = this.editorForm.content;
      this.graphCache = buildWorkflowGraph(this.graphSource);
    }
    return this.graphCache;
  }
}

/** Read-only graph projection of real ComfyUI API-format input references. JSON and forms remain authoritative. */
type GraphNode = { id: string; kind: string; x: number; y: number };
type GraphEdge = { from: string; to: string; input: string; path: string };
export function buildWorkflowGraph(content: string): { nodes: GraphNode[]; edges: GraphEdge[]; width: number; height: number; total: number } | null {
  if (!content.trim() || content.length > 2_000_000) return null;
  try {
    const raw: unknown = JSON.parse(content);
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    const records = Object.entries(raw).filter(([, value]) => !!value && typeof value === 'object' && typeof value.class_type === 'string');
    if (!records.length) return null;
    const limit = 100;
    const visible = records.slice(0, limit);
    const nodeIds = new Set(visible.map(([id]) => id));
    const links: Omit<GraphEdge, 'path'>[] = [];
    for (const [id, record] of visible) {
      if (!record.inputs || typeof record.inputs !== 'object' || Array.isArray(record.inputs)) continue;
      for (const [input, value] of Object.entries(record.inputs)) {
        if (Array.isArray(value) && value.length === 2 && (typeof value[0] === 'string' || typeof value[0] === 'number') && Number.isInteger(value[1]) && nodeIds.has(String(value[0]))) {
          links.push({ from: String(value[0]), to: id, input });
        }
      }
    }
    // Kahn's algorithm: dependency depth determines columns; cycles stay in the last column.
    const incoming = new Map(visible.map(([id]) => [id, links.filter(link => link.to === id).length]));
    const depth = new Map(visible.map(([id]) => [id, 0]));
    const queue = visible.map(([id]) => id).filter(id => incoming.get(id) === 0);
    for (let cursor = 0; cursor < queue.length; cursor++) {
      const current = queue[cursor];
      for (const link of links.filter(value => value.from === current)) {
        depth.set(link.to, Math.max(depth.get(link.to)!, depth.get(current)! + 1));
        incoming.set(link.to, incoming.get(link.to)! - 1);
        if (!incoming.get(link.to)) queue.push(link.to);
      }
    }
    const lastColumn = Math.max(0, ...depth.values()) + 1;
    const rows = new Map<number, number>();
    const nodes = visible.map(([id, record]) => {
      const column = incoming.get(id)! > 0 ? lastColumn : depth.get(id)!;
      const row = rows.get(column) || 0;
      rows.set(column, row + 1);
      return { id, kind: String(record.class_type), x: 16 + column * 205, y: 16 + row * 84 };
    });
    const byId = new Map(nodes.map(node => [node.id, node]));
    const edges = links.map(link => {
      const a = byId.get(link.from)!, b = byId.get(link.to)!;
      const x1 = a.x + 156, y1 = a.y + 29, x2 = b.x, y2 = b.y + 29;
      return { ...link, path: `M ${x1} ${y1} C ${x1 + 24} ${y1}, ${x2 - 24} ${y2}, ${x2} ${y2}` };
    });
    return { nodes, edges, width: Math.max(350, ...nodes.map(node => node.x + 172)), height: Math.max(120, ...nodes.map(node => node.y + 74)), total: records.length };
  } catch { return null; }
}
