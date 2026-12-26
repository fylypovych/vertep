import { Injectable, signal, computed, inject } from '@angular/core';
import { SystemApiService } from '../api/system.api';
import { SystemStatus } from '../models';

export type SystemMode = 'NORMAL' | 'MAINTENANCE' | 'UPDATING' | 'RECOVERING' | 'READ_ONLY' | 'EMERGENCY' | 'UNAVAILABLE';
export type UserRole = 'admin' | 'moderator';

export interface PolicyDecision {
  allowed: boolean;
  reason?: string;
}

// Issue #114/#168.3: this table mirrors the server's authoritative
// ``STATE_OPERATION_POLICY`` (core/system_state.py). A UI mutation is disabled
// in exactly those states in which the CORE middleware would answer 423
// ("Operation <op> is blocked by system state"), so the button and the API
// agree. Keep both tables in lock-step.
const BLOCKED_AFTER_NORMAL: SystemMode[] = ['UPDATING', 'RECOVERING', 'READ_ONLY', 'EMERGENCY', 'UNAVAILABLE'];
const BLOCKED_CREATE_JOB: SystemMode[] = ['UPDATING', 'RECOVERING', 'READ_ONLY', 'EMERGENCY', 'UNAVAILABLE'];
const BLOCKED_BACKUP: SystemMode[] = ['MAINTENANCE', 'UPDATING', 'RECOVERING', 'READ_ONLY', 'EMERGENCY', 'UNAVAILABLE'];
const BLOCKED_RESTORE: SystemMode[] = ['UPDATING', 'READ_ONLY', 'EMERGENCY', 'UNAVAILABLE'];
const BLOCKED_RECOVERY: SystemMode[] = ['NORMAL', 'MAINTENANCE', 'UPDATING', 'READ_ONLY', 'UNAVAILABLE'];

const MUTATION_BLOCKED_IN: Record<string, SystemMode[]> = {
  // POST /api/jobs -> "create_job" (admitted in MAINTENANCE with WAITING_FOR_SYSTEM,
  // except while an update owns that MAINTENANCE: see updateInProgress).
  create_job: BLOCKED_CREATE_JOB,
  // /api/jobs non-create routes -> "mutate_job".
  update_job: BLOCKED_AFTER_NORMAL,
  pause_job: BLOCKED_AFTER_NORMAL,
  resume_job: BLOCKED_AFTER_NORMAL,
  retry_job: BLOCKED_AFTER_NORMAL,
  regenerate_job: BLOCKED_AFTER_NORMAL,
  cancel_job: BLOCKED_AFTER_NORMAL,
  approve_job: BLOCKED_AFTER_NORMAL,
  publish_job: BLOCKED_AFTER_NORMAL,
  delete_job: BLOCKED_AFTER_NORMAL,
  // /api/nodes non-register routes -> "node_control".
  update_worker: BLOCKED_AFTER_NORMAL,
  drain_worker: BLOCKED_AFTER_NORMAL,
  // /api/characters|brands|workflows|channels -> "resource_management".
  create_character: BLOCKED_AFTER_NORMAL,
  update_character: BLOCKED_AFTER_NORMAL,
  delete_character: BLOCKED_AFTER_NORMAL,
  create_brand: BLOCKED_AFTER_NORMAL,
  update_brand: BLOCKED_AFTER_NORMAL,
  delete_brand: BLOCKED_AFTER_NORMAL,
  create_workflow: BLOCKED_AFTER_NORMAL,
  update_workflow: BLOCKED_AFTER_NORMAL,
  delete_workflow: BLOCKED_AFTER_NORMAL,
  create_channel: BLOCKED_AFTER_NORMAL,
  update_channel: BLOCKED_AFTER_NORMAL,
  delete_channel: BLOCKED_AFTER_NORMAL,
  // /api/settings (incl. secrets) -> "configuration".
  update_settings: BLOCKED_AFTER_NORMAL,
  update_secret: BLOCKED_AFTER_NORMAL,
  delete_secret: BLOCKED_AFTER_NORMAL,
  // /api/system/update -> "update".
  start_update: BLOCKED_AFTER_NORMAL,
  // POST /api/system/backups -> "backup" (NORMAL only).
  create_backup: BLOCKED_BACKUP,
  // POST /api/system/backups/<id>/restore -> "restore" (NORMAL/MAINTENANCE/RECOVERING).
  restore_backup: BLOCKED_RESTORE,
  // /api/system/models and /api/models/text -> "model_pull".
  pull_model: BLOCKED_AFTER_NORMAL,
  cancel_pull: BLOCKED_AFTER_NORMAL,
  delete_model: BLOCKED_AFTER_NORMAL,
  // /api/system/recovery -> "recovery" (EMERGENCY/RECOVERING; CORE refuses while an updater runs).
  start_recovery: BLOCKED_RECOVERY,
};

// Job actions a moderator takes on jobs of its own brands (#500 AC2); CORE re-checks.
const MODERATOR_BRAND_ACTIONS = new Set([
  'approve_job', 'publish_job', 'pause_job', 'resume_job', 'retry_job', 'regenerate_job', 'cancel_job',
]);

// A moderator works within its own brands: it may create jobs there (CORE checks
// the brand); everything else stays with the administrator.
const MODERATOR_BLOCKED = new Set([
  'update_job', 'delete_job', 'approve_job', 'publish_job',
  'pause_job', 'resume_job', 'retry_job', 'regenerate_job', 'cancel_job',
  'update_worker', 'drain_worker',
  'create_character', 'update_character', 'delete_character',
  'create_brand', 'update_brand', 'delete_brand',
  'create_workflow', 'update_workflow', 'delete_workflow',
  'create_channel', 'update_channel', 'delete_channel',
  'update_settings', 'start_update',
  'create_backup', 'restore_backup', 'delete_secret', 'update_secret',
  'pull_model', 'cancel_pull', 'delete_model', 'start_recovery',
]);


// Issue #168.3/#114: only these six states are authoritative. Anything else
// (unknown string, missing payload, rejected request) must fail closed.
const KNOWN_MODES: readonly SystemMode[] = [
  'NORMAL', 'MAINTENANCE', 'UPDATING', 'RECOVERING', 'READ_ONLY', 'EMERGENCY',
];

@Injectable({ providedIn: 'root' })
export class PolicyService {
  private systemApi = inject(SystemApiService);
  // Issue #168.3/#114: the pre-load state must not be the permissive NORMAL.
  // Until the first authoritative /api/status answer arrives the policy blocks
  // every guarded mutation instead of optimistically granting it.
  readonly systemState = signal<SystemMode>('UNAVAILABLE');
  readonly userRole = signal<UserRole>('moderator');
  /** Display name of the last server-validated identity; never a source of permissions. */
  readonly userName = signal<string | null>(null);
  /** Brands of a moderator (null: administrator, every brand). */
  readonly userBrands = signal<string[] | null>([]);
  readonly systemReason = signal<string | null>('Стан системи ще не визначено');
  // Distinguishes "still loading" from "loaded as UNAVAILABLE" so the UI can
  // tell a transient wait apart from a real failure.
  readonly stateLoaded = signal(false);
  // Mirrors update_owns_maintenance() in core/system_state.py.
  readonly updateInProgress = signal(false);

  readonly isNormal = computed(() => this.systemState() === 'NORMAL');
  readonly isReadOnly = computed(() => this.systemState() === 'READ_ONLY');
  readonly isUpdating = computed(() => this.systemState() === 'UPDATING');
  readonly isMaintenance = computed(() => this.systemState() === 'MAINTENANCE');
  readonly isEmergency = computed(() => this.systemState() === 'EMERGENCY');
  readonly isRecovering = computed(() => this.systemState() === 'RECOVERING');
  readonly isUnavailable = computed(() => this.systemState() === 'UNAVAILABLE');

  refresh(): void {
    this.systemApi.status().subscribe({
      next: (status) => this.applyStatus(status),
      error: () => this.applyStatusError(),
    });
  }

  /** Reuse the shell's existing authoritative status poll, rather than issuing
   * another status request solely to keep mutation policy up to date. */
  applyStatus(s: SystemStatus): void {
    // Issue #168.3/#114: missing or unknown states fail closed as UNAVAILABLE.
    const raw = s.system?.state;
    if (!raw) {
      this.systemState.set('UNAVAILABLE');
      this.systemReason.set('Стан системи невідомий');
    } else if (!KNOWN_MODES.includes(raw as SystemMode)) {
      this.systemState.set('UNAVAILABLE');
      this.systemReason.set('Невідомий стан системи');
    } else {
      this.systemState.set(raw as SystemMode);
      this.systemReason.set(s.system?.reason || null);
    }
    const operation = s.system?.operation_id || '';
    this.updateInProgress.set(raw === 'MAINTENANCE' && !!operation && !operation.startsWith('restore:'));
    this.stateLoaded.set(true);
  }

  applyStatusError(): void {
    this.systemState.set('UNAVAILABLE');
    this.systemReason.set('Неможливо отримати стан системи');
    this.stateLoaded.set(true);
  }

  can(action: string, brandId?: string | null): PolicyDecision {
    const ownBrand = !!brandId && (this.userBrands() ?? []).includes(brandId);
    if (this.userRole() === 'moderator' && action === 'create_job' && !(this.userBrands() ?? []).length) {
      // A moderator without brands has nothing to create jobs for (CORE refuses it too).
      return { allowed: false, reason: 'Недостатньо прав' };
    }
    if (this.userRole() === 'moderator' && MODERATOR_BLOCKED.has(action)
        && !(ownBrand && MODERATOR_BRAND_ACTIONS.has(action))) {
      return { allowed: false, reason: 'Недостатньо прав' };
    }
    // Issue #168.3/#114: while the authoritative state is unknown every guarded
    // mutation stays blocked; a request that never resolves must not grant
    // access by omission.
    if (!this.stateLoaded()) {
      return { allowed: false, reason: 'Стан системи ще не визначено' };
    }
    if (action === 'create_job' && this.updateInProgress()) {
      return { allowed: false, reason: 'Створення завдань вимкнено на час оновлення' };
    }
    const blocked = MUTATION_BLOCKED_IN[action];
    if (blocked && blocked.includes(this.systemState())) {
      return { allowed: false, reason: `Система у стані ${this.systemState()}${this.systemReason() ? ': ' + this.systemReason() : ''}` };
    }
    return { allowed: true };
  }

  disabledReason(action: string, brandId?: string | null): string | null {
    const d = this.can(action, brandId);
    return d.allowed ? null : d.reason || null;
  }
}
