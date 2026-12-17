import { Directive, OnInit, OnDestroy, computed, signal } from '@angular/core';
import { Observable, Subscription, forkJoin, of, switchMap, timer } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { PolicyService } from '../core/services/policy.service';
import { NavigationStateService } from '../core/services/navigation-state.service';
import { CatalogModule, CatalogNode, CoreRuntimeApiService, CoreRuntimeState, ModuleManagementApiService } from '../core/api/modules.api';
const STATE_TEXT: Record<string, string> = {
  NOT_INSTALLED: 'Не встановлено', INSTALLED: 'Встановлено', ACTIVE: 'Активний', INACTIVE: 'Вимкнено', FAILED: 'Збій',
  SYSTEM: 'Системний компонент',
};

const REASON_TEXT: Record<string, string> = {
  self_test_not_passed: 'Самоперевірка не пройдена', core_incompatible: 'Несумісна версія CORE',
  placement_required: 'Не вибрано вузол', not_placed_on_node: 'Не розміщено на цьому вузлі',
  permission_approval_required: 'Права не погоджено', lifecycle_installed: 'Ще не активовано',
  lifecycle_inactive: 'Вимкнено', lifecycle_failed: 'Збій модуля', bundled_not_managed: 'Служба доступна. Модуль ще не зареєстровано',
  interface_conflict: 'Конфлікт інтерфейсів', endpoint_missing: 'Немає адреси екземпляра', dependency_cycle: 'Циклічна залежність',
};

/**
 * One administrator choice: module and target node (#496). Worker, capabilities and
 * deployment roles stay internal; a node that cannot run a module shows why and
 * cannot be selected, and nothing is shown ready without a Worker report.
 */

@Directive()
export abstract class ModuleManagementController implements OnInit, OnDestroy {
  modules = signal<CatalogModule[]>([]);
  nodes = signal<CatalogNode[]>([]);
  hasGpu = computed(() => this.nodes().some(node => node.gpu_available === true));
  core = signal<CoreRuntimeState | null>(null);
  error = signal<string | null>(null);
  busy = signal(false);
  isAdmin = computed(() => this.policy.userRole() === 'admin');

  constructor(
    private api: ModuleManagementApiService,
    private runtime: CoreRuntimeApiService,
    private policy: PolicyService,
    private navState: NavigationStateService,
  ) {}

  private poll?: Subscription;
  ngOnInit(): void { this.poll = timer(0, 3000).subscribe(() => this.refreshRuntime()); this.load(); }
  ngOnDestroy(): void { this.poll?.unsubscribe(); }
  private refreshRuntime(): void {
    this.runtime.state().pipe(catchError(() => of(null))).subscribe(core => this.core.set(core));
    // While a node is starting a module, keep its bar moving without a manual reload.
    if (!this.busy() && this.modules().some(module => this.initialSetupPending(module) ||
        (!module.system && this.progress(module).waiting))) {
      this.api.catalog().pipe(catchError(() => of(null))).subscribe(catalog => {
        if (catalog) { this.modules.set(catalog.modules); this.nodes.set(catalog.nodes); }
      });
    }
  }

  initialSetupPending(module: CatalogModule): boolean {
    const state = module.initial_setup?.state;
    return state === 'pending' || state === 'installing' || state === 'installed' || state === 'waiting';
  }

  load(): void {
    forkJoin({ catalog: this.api.catalog(), core: this.runtime.state().pipe(catchError(() => of(null))) }).subscribe({
      next: ({ catalog, core }) => {
        this.modules.set(catalog.modules);
        this.nodes.set(catalog.nodes);
        this.core.set(core);
      },
      error: (error: Error) => this.error.set(error.message),
    });
  }

  stateText(state: string): string { return STATE_TEXT[state] || state; }
  reasonText(reason: string): string {
    if (reason.startsWith('dependency_unmet:')) return 'Залежність не виконана';
    if (reason.startsWith('interface_unmet:')) return 'Потрібний інтерфейс недоступний';
    return REASON_TEXT[reason] || reason;
  }
  isCore(nodeId: string): boolean { return this.nodes().some(node => node.node_id === nodeId && node.role === 'core'); }
  approved(module: CatalogModule): boolean { return module.permissions.every(item => module.approved_permissions.includes(item)); }
  runtimePending(): boolean {
    const runtime = this.core();
    return !!runtime?.queued || ['QUEUED', 'APPLYING'].includes(runtime?.deployment?.state || '');
  }
  /** Same deployment states the system executor reports (formerly the roles tab). */
  deploymentText(runtime: CoreRuntimeState): string {
    const deployment = runtime.deployment || {};
    if (deployment.stalled) return 'Потрібна перевірка системного виконавця';
    if (deployment.state === 'FAILED') return 'Застосування не вдалося';
    if (deployment.state === 'SUCCEEDED') return 'Локальне розгортання застосовано; готовність показано окремо';
    return ({ QUEUED: 'Очікує системного виконавця', PREPARING: 'Підготовка розгортання', PULLING: 'Завантаження служб',
      STARTING: 'Запуск служб', VERIFYING: 'Перевірка готовності служб', STOPPING: 'Вимкнення зайвих служб' } as Record<string, string>)[deployment.phase || '']
      || (runtime.queued ? 'Очікує системного виконавця' : '');
  }

  /** Older responses used role aliases; compose one canonical module selection. */
  private runtimeSelection(active: string[], moduleId: string): string[] {
    return [...new Set([...active, moduleId].map(id => id === 'gpu' ? 'image' : id === 'voice' ? 'audio' : id))];
  }

  /** One click places (or removes) the module on a node; it is saved at once. */
  place(module: CatalogModule, nodeId: string, on: boolean): void {
    const current = module.placement.filter(item => item !== nodeId);
    const nextPlacement = on ? [...current, nodeId] : current;
    const entry = module.nodes.find(n => n.node_id === nodeId);
    if (on && module.runtime_role && this.isCore(nodeId) && entry?.runtime_missing && this.core()) {
      const active = this.core()!.active_roles || [];
      const prep$ = this.runtime.prepare(this.runtimeSelection(active, module.runtime_role));
      this.act(prep$.pipe(switchMap(() => this.api.placement(module.module_id, nextPlacement))), module.module_id);
      return;
    }
    this.act(this.api.placement(module.module_id, nextPlacement), module.module_id);
  }
  /** A placed node passed its self-test. The lifecycle alone may still be blocking the instance. */
  reported(module: CatalogModule): boolean {
    return module.nodes.some(entry => module.placement.includes(entry.node_id) &&
      entry.instance?.version === module.version && entry.instance.reasons.every(reason => reason.startsWith('lifecycle_')));
  }
  /** Why «Активувати» is not available yet: the first unfinished step. */
  activationBlocker(module: CatalogModule): string | null {
    if (module.state === 'NOT_INSTALLED') return 'Спершу встановіть модуль';
    if (!module.placement.length) return 'Спершу розмістіть модуль на вузлі';
    if (module.permissions.length && !this.approved(module)) return 'Спершу погодьте права';
    if (!this.reported(module)) return 'Чекаємо на запуск модуля на вузлі';
    return null;
  }

  /** Five steps of the card as one bar: completed steps × 20%; amber while the node is starting the module. */
  progress(module: CatalogModule): { done: number; percent: number; label: string; waiting: boolean } {
    const steps = [module.state !== 'NOT_INSTALLED', module.placement.length > 0, this.approved(module),
      this.reported(module), module.state === 'ACTIVE'];
    const done = steps.findIndex(ok => !ok);
    const count = done < 0 ? 5 : done;
    const waiting = count === 3;
    const label = count === 5 ? 'Модуль активний'
      : waiting ? (this.runtimePending() && this.core() ? this.deploymentText(this.core()!) : '') || 'Вузол запускає модуль'
      : count === 4 ? 'Готовий до активації' : this.activationBlocker(module) || '';
    return { done: count, percent: count * 20, label, waiting };
  }

  /** The answer appears in the card the administrator acted on, not above the list (out of view). */
  moduleError = signal<{ module: string; message: string } | null>(null);

  private act(request: Observable<unknown>, moduleId?: string): void {
    this.busy.set(true);
    this.error.set(null);
    this.moduleError.set(null);
    request.subscribe({
      next: () => {
        this.busy.set(false);
        this.load();
        this.navState.refreshModules().subscribe();
        this.navState.refreshBackup();
      },
      error: (error: Error) => {
        this.busy.set(false);
        if (moduleId) this.moduleError.set({ module: moduleId, message: error.message });
        else this.error.set(error.message);
        this.load();
      },
    });
  }

  run(action: string, body: Record<string, unknown>): void {
    this.act(this.api.lifecycle(action, body), String(body['module_id'] ?? body['bundled'] ?? '') || undefined);
  }
  approve(module: CatalogModule): void { this.act(this.api.approve(module.module_id, module.permissions), module.module_id); }
  prepareCore(role: string): void {
    const runtime = this.core();
    if (!runtime) return;
    const active = runtime.active_roles || [];
    this.act(this.runtime.prepare(this.runtimeSelection(active, role)));
  }
  uninstall(module: CatalogModule): void {
    if (window.confirm(`${module.label}: видалити модуль? Перед видаленням буде створено й перевірено архів даних.`)) {
      this.run('uninstall', { module_id: module.module_id, confirm: true });
    }
  }
}
