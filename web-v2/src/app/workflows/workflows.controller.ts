import { TPipe } from '../core/i18n/t.pipe';
import { Directive, OnInit, signal, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { from, of } from 'rxjs';
import { catchError, map, mergeMap, toArray } from 'rxjs/operators';
import { ResourcesApiService } from '../core/api/resources.api';
import { ToastService } from '../core/services/toast.service';
import { ConfirmService } from '../core/services/confirm.service';
import { PolicyService } from '../core/services/policy.service';
import { Workflow, WorkflowValidation, WorkflowVersion, WorkflowUsage, WorkflowFormSchema } from '../core/models';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';

type WorkflowEditableInput = {
  node_id: string;
  class_type: string;
  input_name: string;
  current_value: unknown;
  type?: 'str' | 'int' | 'float' | 'bool';
};

function coerceInputValue(value: unknown, type?: string): unknown {
  if (type === 'str') return String(value);
  if (type === 'bool') {
    if (value === true || value === 'true') return true;
    if (value === false || value === 'false') return false;
    throw new Error('Логічне поле має містити true або false');
  }
  if (type === 'int' || type === 'float') {
    const number = Number(value);
    if (value === null || String(value).trim() === '' || !Number.isFinite(number)
        || (type === 'int' && !Number.isInteger(number))) {
      throw new Error(type === 'int' ? 'Поле має містити ціле число' : 'Поле має містити число');
    }
    return number;
  }
  return value;
}

@Directive()
export abstract class WorkflowsController implements OnInit {
  workflows = signal<Workflow[]>([]);
  loading = signal(false);
  error = signal<string | null>(null);
  saving = signal(false);
  showEditor = signal(false);
  activeTab = signal<'json' | 'form' | 'report'>('form');
  editingWf: Workflow | null = null;
  editorForm: { kind: string; name: string; content: string } = { kind: 'image', name: '', content: '' };
  validationReport = signal<WorkflowValidation | null>(null);
  formSchema = signal<WorkflowFormSchema | null>(null);
  private validateTimer: ReturnType<typeof setTimeout> | null = null;
  private originalContent = '';

  showVersions = signal(false);
  activeVersionWf: Workflow | null = null;
  versionsList = signal<WorkflowVersion[]>([]);

  showConflictModal = signal(false);
  conflictMessage = signal('');
  conflictUsage = signal<WorkflowUsage | null>(null);
  pendingDeleteWf: Workflow | null = null;

  constructor(
    private resources: ResourcesApiService,
    private toast: ToastService,
    private confirm: ConfirmService,
    public policy: PolicyService,
  ) {}

  get canCreateWorkflow(): boolean { return this.policy.can('create_workflow').allowed; }
  get createWorkflowReason(): string | null { return this.policy.disabledReason('create_workflow'); }
  get canUpdateWorkflow(): boolean { return this.policy.can('update_workflow').allowed; }
  get updateWorkflowReason(): string | null { return this.policy.disabledReason('update_workflow'); }
  get canDeleteWorkflow(): boolean { return this.policy.can('delete_workflow').allowed; }
  get deleteWorkflowReason(): string | null { return this.policy.disabledReason('delete_workflow'); }
  get canSaveWorkflow(): boolean { return this.policy.can(this.editingWf ? 'update_workflow' : 'create_workflow').allowed; }
  get saveWorkflowReason(): string | null { return this.policy.disabledReason(this.editingWf ? 'update_workflow' : 'create_workflow'); }

  ngOnInit(): void {
    this.loadWorkflows();
  }

  usageMap = signal<Record<string, string[]>>({});

  loadUsageMap(items: Workflow[]): void {
    this.usageMap.set({});
    if (items.length === 0) {
      this.usageMap.set({});
      return;
    }
    from(items).pipe(
      mergeMap((wf) =>
        this.resources.workflowUsage(wf.kind, wf.name).pipe(
          map((usage) => [wf.kind + '/' + wf.name, this.usageLabels(usage)] as const),
          catchError(() => of([wf.kind + '/' + wf.name, ['Не вдалося перевірити залежності']] as const))
        ), 2),
      toArray()
    ).subscribe((entries) => this.usageMap.set(Object.fromEntries(entries)));
  }

  private usageLabels(usage: WorkflowUsage | null): string[] {
    if (!usage) return [];
    return [
      ...(usage.automatic || []).map((item) => item.label),
      ...usage.characters.map((char) => `персонаж: ${char.character_id}`),
      ...usage.jobs.map((job) => `завдання: ${job.job_id}`),
    ];
  }

  loadWorkflows(): void {
    this.loading.set(true);
    this.error.set(null);
    this.resources.workflows().subscribe({
      next: (wfs) => {
        this.workflows.set(wfs);
        this.loading.set(false);
        this.loadUsageMap(wfs);
      },
      error: (err) => { this.error.set(err.message); this.loading.set(false); this.usageMap.set({}); },
    });
  }

  openEditor(): void {
    this.editingWf = null;
    this.editorForm = { kind: 'image', name: '', content: '' };
    this.originalContent = '';
    this.activeTab.set('form');
    this.validationReport.set(null);
    this.formSchema.set(null);
    this.showEditor.set(true);
  }

  editWorkflow(wf: Workflow): void {
    this.editingWf = wf;
    this.editorForm = { kind: wf.kind, name: wf.name, content: '' };
    this.originalContent = '';
    this.activeTab.set('form');
    this.resources.workflow(wf.kind, wf.name).subscribe({
      next: (data) => {
        this.editorForm.content = JSON.stringify(data.workflow, null, 2);
        this.originalContent = this.editorForm.content;
        this.validationReport.set(data.validation);
        this.loadFormSchema(wf.kind, wf.name);
      },
      error: (err) => this.toast.show(err.message || 'Не вдалося завантажити сценарій', 'error'),
    });
  }

  loadFormSchema(kind: string, name: string): void {
    this.resources.workflowForm(kind, name).subscribe({
      next: (schema) => this.showForm(schema),
      error: () => this.showForm(null),
    });
  }

  /** The editor opens with its final fields: a schema arriving later would reorder them under the user's edits. */
  private showForm(schema: WorkflowFormSchema | null): void {
    this.formSchema.set(this.syncFormFromContent(schema) ?? schema);
    this.showEditor.set(true);
  }

  /** A template exported from ComfyUI replaces the content; the operator never sees or types JSON. */
  async importFile(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    let parsed: unknown;
    try { parsed = JSON.parse(await file.text()); } catch { parsed = null; }
    input.value = '';
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      this.toast.show('Файл не є шаблоном ComfyUI', 'error');
      return;
    }
    this.editorForm.content = JSON.stringify(parsed, null, 2);
    if (!this.editorForm.name.trim()) this.editorForm.name = file.name;
    this.formSchema.set(null);
    this.openFormTab();
    this.runValidation();
  }

  openFormTab(): void {
    this.activeTab.set('form');
    // Existing fields already follow the content; new objects here would orphan an edit typed before the next render.
    if (!this.formSchema()) this.formSchema.set(this.syncFormFromContent(null));
  }

  onJsonChange(): void {
    if (this.validateTimer) clearTimeout(this.validateTimer);
    this.validateTimer = setTimeout(() => this.runValidation(), 250);
    const schema = this.formSchema();
    if (schema) this.formSchema.set(this.syncFormFromContent(schema) ?? schema);
  }

  private runValidation(): void {
    const raw = this.editorForm.content.trim();
    if (!raw) {
      this.validationReport.set(null);
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      this.validationReport.set({
        valid: false,
        errors: ['Невалідний формат JSON'],
        warnings: [],
        schema: { node_count: 0, node_types: [], has_placeholders: [] },
      });
      return;
    }
    this.resources.validateWorkflow(parsed).subscribe({
      next: (report) => this.validationReport.set(report),
      error: (err) => this.toast.show(err.message || 'Помилка валідації', 'error'),
    });
  }

  /** Typing reaches the template at once: Save must not drop the last edit. */
  onFieldInput(item: WorkflowEditableInput): void {
    try { this.writeInputs([item]); } catch { /* unfinished value; reported on change and on save */ }
  }

  updateJsonFromForm(item?: WorkflowEditableInput): boolean {
    const schema = this.formSchema();
    if (!schema) return true;
    try {
      this.writeInputs(item ? [item] : (schema.schema.editable_inputs || []));
    } catch (error) {
      this.toast.show(error instanceof Error ? error.message : 'Некоректне значення поля', 'error');
      return false;
    }
    if (item) this.runValidation();
    return true;
  }

  private writeInputs(targets: WorkflowEditableInput[]): void {
    const parsed = JSON.parse(this.editorForm.content);
    let changed = false;
    for (const target of targets) {
      const inputs = parsed[target.node_id]?.inputs;
      if (!inputs || !(target.input_name in inputs) || inputs[target.input_name] === target.current_value) continue;
      inputs[target.input_name] = coerceInputValue(target.current_value, target.type);
      changed = true;
    }
    if (changed) this.editorForm.content = JSON.stringify(parsed, null, 2);
  }

  private syncFormFromContent(schema: WorkflowFormSchema | null): WorkflowFormSchema | null {
    let parsed: Record<string, unknown> | null = null;
    const raw = this.editorForm.content.trim();
    if (raw) {
      try {
        const value: unknown = JSON.parse(raw);
        if (value && typeof value === 'object' && !Array.isArray(value)) {
          parsed = value as Record<string, unknown>;
        }
      } catch {
        return schema;
      }
    }
    const existing = schema?.schema.editable_inputs;
    const editable: WorkflowEditableInput[] = existing
      ? existing.map((item) => {
          const value = this.inputValueFromJson(parsed, item.node_id, item.input_name);
          return value === undefined ? { ...item } : { ...item, current_value: value };
        })
      : this.deriveEditableInputs(parsed);
    if (!schema) {
      return {
        kind: this.editorForm.kind,
        name: this.editorForm.name,
        schema: { placeholders: [], node_types: [], editable_inputs: editable },
      };
    }
    return { ...schema, schema: { ...schema.schema, editable_inputs: editable } };
  }

  private inputValueFromJson(parsed: Record<string, unknown> | null, nodeId: string, inputName: string): unknown {
    const node = parsed?.[nodeId];
    if (!node || typeof node !== 'object') return undefined;
    const inputs = (node as Record<string, unknown>)['inputs'];
    if (!inputs || typeof inputs !== 'object') return undefined;
    const inputsMap = inputs as Record<string, unknown>;
    return inputName in inputsMap ? inputsMap[inputName] : undefined;
  }

  private deriveEditableInputs(parsed: Record<string, unknown> | null): WorkflowEditableInput[] {
    if (!parsed) return [];
    const items: WorkflowEditableInput[] = [];
    for (const [nodeId, node] of Object.entries(parsed)) {
      if (!node || typeof node !== 'object' || Array.isArray(node)) continue;
      const nodeMap = node as Record<string, unknown>;
      const inputs = nodeMap['inputs'];
      if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) continue;
      for (const [inputName, value] of Object.entries(inputs as Record<string, unknown>)) {
        const kind = typeof value;
        if (kind !== 'string' && kind !== 'number' && kind !== 'boolean') continue;
        items.push({
          node_id: nodeId,
          class_type: typeof nodeMap['class_type'] === 'string' ? nodeMap['class_type'] : '',
          input_name: inputName,
          current_value: value,
          type: kind === 'boolean' ? 'bool' : kind === 'string' ? 'str' : (Number.isInteger(value) ? 'int' : 'float'),
        });
      }
    }
    return items;
  }

  viewVersions(wf: Workflow): void {
    this.activeVersionWf = wf;
    this.resources.workflowVersions(wf.kind, wf.name).subscribe({
      next: (list) => {
        this.versionsList.set(list);
        this.showVersions.set(true);
      },
      error: (err) => this.toast.show(err.message || 'Помилка завантаження історії', 'error'),
    });
  }

  restoreVersion(version: number): void {
    if (!this.canUpdateWorkflow) return;
    if (!this.activeVersionWf) return;
    const wf = this.activeVersionWf;
    this.resources.restoreWorkflowVersion(wf.kind, wf.name, version).subscribe({
      next: () => {
        this.toast.show(`Версію ${version} успішно відновлено`, 'success');
        this.showVersions.set(false);
        this.loadWorkflows();
      },
      error: (err) => this.toast.show(err.message || 'Помилка відновлення версії', 'error'),
    });
  }

  closeEditor(saved = false): void {
    if (!saved && this.hasUnsavedChanges()) {
      if (!confirm('Є незбережені зміни. Закрити без збереження?')) return;
    }
    this.cancelPendingValidation();
    this.showEditor.set(false);
    this.editingWf = null;
    this.editorForm = { kind: 'image', name: '', content: '' };
    this.validationReport.set(null);
    this.formSchema.set(null);
    this.activeTab.set('form');
  }

  private cancelPendingValidation(): void {
    if (this.validateTimer) {
      clearTimeout(this.validateTimer);
      this.validateTimer = null;
    }
  }

  hasUnsavedChanges(): boolean {
    if (!this.editorForm.name.trim() && !this.editorForm.content.trim()) return false;
    if (this.editingWf) {
      return this.editorForm.content.trim() !== (this.originalContent || '').trim();
    }
    return this.editorForm.name.trim().length > 0 || this.editorForm.content.trim().length > 0;
  }

  saveWorkflow(): void {
    if (!this.canSaveWorkflow) return;
    if (!this.editorForm.name.trim()) {
      this.toast.show('Назва є обов\'язковою', 'error');
      return;
    }
    if (!this.editorForm.content.trim()) {
      this.toast.show('Завантажте файл шаблону, щоб налаштувати його параметри.', 'error');
      return;
    }
    if (!this.updateJsonFromForm()) return;
    this.saving.set(true);
    let content: Record<string, unknown>;
    try {
      content = this.editorForm.content ? JSON.parse(this.editorForm.content) : {};
    } catch {
      this.toast.show('Невалідний JSON', 'error');
      this.saving.set(false);
      return;
    }

    if (this.editingWf) {
      this.resources.saveWorkflow(this.editingWf.kind, this.editingWf.name, content, true).subscribe({
        next: () => {
          this.closeEditor(true);
          this.loadWorkflows();
          this.saving.set(false);
          this.toast.show('Сценарій збережено', 'success');
        },
        error: (err) => { this.saving.set(false); this.toast.show(err.message || 'Помилка збереження', 'error'); },
      });
    } else {
      this.resources.saveWorkflow(this.editorForm.kind, this.editorForm.name, content).subscribe({
        next: () => {
          this.closeEditor(true);
          this.loadWorkflows();
          this.saving.set(false);
          this.toast.show('Сценарій створено', 'success');
        },
        error: (err) => { this.saving.set(false); this.toast.show(err.message || 'Помилка створення', 'error'); },
      });
    }
  }

  deleteWorkflow(wf: Workflow): void {
    if (!this.canDeleteWorkflow) return;
    this.confirm.confirm({ title: 'Видалити сценарій', message: `Ви впевнені, що хочете видалити ${wf.kind}/${wf.name}?` }).subscribe((ok) => {
      if (!ok) return;
      this.resources.deleteWorkflow(wf.kind, wf.name).subscribe({
        next: () => { this.loadWorkflows(); this.toast.show('Сценарій видалено', 'success'); },
        error: (err) => {
          const detail = (err as { detail?: { message?: string; usage?: WorkflowUsage } })?.detail;
          if (detail && typeof detail === 'object' && detail.usage) {
            this.pendingDeleteWf = wf;
            this.conflictMessage.set(detail.message || 'Сценарій використовується');
            this.conflictUsage.set(detail.usage);
            this.showConflictModal.set(true);
          } else if (err.status === 409) {
            this.pendingDeleteWf = wf;
            this.conflictMessage.set(detail?.message || err.message || 'Сценарій використовується у персонажах або завданнях');
            this.conflictUsage.set(null);
            this.showConflictModal.set(true);
          } else {
            this.toast.show(err.message || 'Помилка видалення', 'error');
          }
        },
      });
    });
  }

  forceDeleteWorkflow(): void {
    if (!this.canDeleteWorkflow) return;
    if (!this.pendingDeleteWf) return;
    const wf = this.pendingDeleteWf;
    this.resources.deleteWorkflow(wf.kind, wf.name, true).subscribe({
      next: () => {
        this.showConflictModal.set(false);
        this.pendingDeleteWf = null;
        this.loadWorkflows();
        this.toast.show('Сценарій видалено примусово', 'success');
      },
      error: (err) => this.toast.show(err.message || 'Помилка примусового видалення', 'error'),
    });
  }
}
