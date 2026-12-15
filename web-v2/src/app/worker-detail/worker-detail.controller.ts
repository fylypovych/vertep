import { panelRoutePrefix } from '../core/services/ui-version.service';
import { TPipe } from '../core/i18n/t.pipe';
import { Directive, Component, OnInit, OnDestroy, signal, computed, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterModule } from '@angular/router';
import { ActivatedRoute, Router } from '@angular/router';
import { timer, Subscription } from 'rxjs';
import { WorkersApiService } from '../core/api/workers.api';
import { ToastService } from '../core/services/toast.service';
import { PolicyService } from '../core/services/policy.service';
import { NodeDetail, NodeActionPayload } from '../core/models';
import { percentLabel, roleLabel, workerStatusLabel } from '../core/presentation';
import { VertepDatePipe } from '../shared/vertep-date.pipe';

@Directive()
export abstract class WorkerDetailController implements OnInit, OnDestroy {
  node = signal<NodeDetail | null>(null);
  loading = signal(true);
  error = signal<string | null>(null);
  actioning = signal(false);
  allowedCapabilities = signal<string[]>([]);
  capabilitiesSaving = signal(false);
  private pollSub: Subscription | null = null;
  private editingCapabilities = false;

  readonly defaultCapabilities: string[] = [
    'image_generation', 'image_upscale', 'controlnet', 'inpainting', 'video_generation',
    'video_assembly', 'text_generation', 'speech_synthesis', 'speech_recognition',
    'lora_training', 'avatar_lipsync', 'publishing', 'backup', 'snapshot', 'archive',
    'metrics', 'logs', 'alerting',
  ];

  readonly allActions: { value: NodeActionPayload['action']; label: string }[] = [
    { value: 'drain', label: 'Завершити поточну роботу' },
    { value: 'resume', label: 'Відновити роботу' },
    { value: 'quarantine', label: 'Ізолювати' },
    { value: 'unquarantine', label: 'Зняти ізоляцію' },
    { value: 'self-test', label: 'Самодіагностика' },
    { value: 'disable', label: 'Вимкнути' },
    { value: 'enable', label: 'Увімкнути' },
    { value: 'restart', label: 'Перезапустити' },
    { value: 'logs', label: 'Переглянути логи' },
    { value: 'update', label: 'Оновити' },
  ];

  constructor(
    private route: ActivatedRoute,
    private router: Router,
    private workersApi: WorkersApiService,
    private toast: ToastService,
    readonly policy: PolicyService,
  ) {}

  ngOnInit(): void {
    this.loadNode();
    this.pollSub = timer(10000, 10000).subscribe(() => this.loadNode(true));
  }

  ngOnDestroy(): void {
    this.pollSub?.unsubscribe();
  }

  nodeOutFunc = this.node;

  isOnline = computed(() => {
    const n = this.node();
    return !!n && n.status !== 'OFFLINE';
  });

  statusLabel = computed(() => {
    const n = this.node();
    if (!n) return 'Не визначено';
    return workerStatusLabel(n.status);
  });

  nodeTypeLabel(role: string): string { return roleLabel(role); }
  nodeStatus(status: string): string { return workerStatusLabel(status); }
  percent(value?: number | null): string { return percentLabel(value) ?? '—'; }
  capabilityBackends(): Array<{ capability: string; backend: string }> {
    return Object.entries(this.node()?.capability_backends || {}).map(([capability, backend]) => ({ capability, backend }));
  }

  heartbeatAge = computed(() => {
    const n = this.node();
    if (!n || !n.runtime) return null;
    const lastSeen = n.runtime.last_seen;
    if (!lastSeen) return null;
    const last = new Date(lastSeen);
    const now = new Date();
    const diffSec = Math.floor((now.getTime() - last.getTime()) / 1000);
    if (diffSec < 60) return diffSec + 'c';
    const diffMin = Math.floor(diffSec / 60);
    return diffMin + 'хв';
  });

  selfTestStatus = computed(() => {
    const n = this.node();
    if (!n) return null;
    const combined = n.runtime?.self_test || n.self_test;
    if (!combined || typeof combined !== 'object') return null;
    return JSON.stringify(combined, null, 2);
  });

  isBusy = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'BUSY' || !!n.current_task);
  });

  isQuarantined = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'QUARANTINED' || n.update_state?.desired_state === 'QUARANTINED');
  });

  isDisabled = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'OFFLINE' && n.update_state?.desired_state === 'DISABLED');
  });

  availableActions = computed(() => {
    const n = this.node();
    if (!n) return [];
    const status = n.status;
    const desired = n.update_state?.desired_state;
    return this.allActions.filter((a: { value: NodeActionPayload['action']; label: string }) => {
      switch (a.value) {
        case 'drain': return status !== 'DRAINING' && status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'resume': return status === 'DRAINING' || status === 'UPDATING' || desired === 'DRAINING';
        case 'quarantine': return status !== 'QUARANTINED' && status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'unquarantine': return status === 'QUARANTINED' || desired === 'QUARANTINED';
        case 'self-test': return status !== 'BUSY' && status !== 'SELF_TESTING' && status !== 'OFFLINE';
        case 'disable': return status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'enable': return desired === 'DISABLED';
        case 'restart': return status !== 'OFFLINE' && status !== 'UPDATING';
        case 'update': return status !== 'OFFLINE' && status !== 'UPDATING';
        case 'logs': return true;
        default: return true;
      }
    });
  });

  loadNode(background = false): void {
    this.loading.set(!background || !this.node());
    this.error.set(null);
    this.workersApi.getNode(this.route.snapshot.paramMap.get('id') || '').subscribe({
      next: (n) => {
        this.node.set(n);
        if (!this.editingCapabilities && !this.capabilitiesSaving()) {
          this.allowedCapabilities.set([...(n.allowed_capabilities ?? n.capabilities ?? [])]);
        }
        this.loading.set(false);
      },
      error: (err) => {
        if (!background || !this.node()) this.error.set(err.message || 'Не вдалося завантажити вузол');
        this.loading.set(false);
      },
    });
  }

  knownCapabilities(): string[] {
    const current = this.node();
    const discovered = current?.detected_capabilities ?? current?.capabilities ?? [];
    const allowed = this.allowedCapabilities();
    return Array.from(new Set([...discovered, ...allowed, ...this.defaultCapabilities]));
  }

  toggleCapability(capability: string, event: Event): void {
    this.editingCapabilities = true;
    const checked = (event.target as HTMLInputElement).checked;
    this.allowedCapabilities.update(current => checked
      ? Array.from(new Set([...current, capability]))
      : current.filter(item => item !== capability));
  }

  saveCapabilities(): void {
    const current = this.node();
    if (!current || !this.policy.can('update_worker').allowed) return;
    this.capabilitiesSaving.set(true);
    this.workersApi.updateCapabilities(current.node_id, this.allowedCapabilities()).subscribe({
      next: (updated) => {
        this.editingCapabilities = false;
        this.capabilitiesSaving.set(false);
        this.node.set(updated);
        this.allowedCapabilities.set([...(updated.allowed_capabilities ?? updated.capabilities ?? [])]);
        this.toast.show('Можливості вузла оновлено', 'success');
      },
      error: (err) => {
        this.capabilitiesSaving.set(false);
        this.toast.show(err.message || 'Не вдалося оновити можливості вузла', 'error');
      },
    });
  }

  get routePrefix(): string {
    return panelRoutePrefix(this.router.url);
  }

  runAction(action: NodeActionPayload): void {
    if (action.action === 'logs') {
      const nodeName = this.node()?.node_name;
      if (nodeName) {
        this.router.navigate([this.routePrefix + '/logs'], { queryParams: { node_name: nodeName } });
      }
      return;
    }
    this.actioning.set(true);
    this.workersApi.action(this.route.snapshot.paramMap.get('id') || '', action).subscribe({
      next: () => {
        this.actioning.set(false);
        this.toast.show('Дія застосована', 'success');
        this.loadNode();
      },
      error: (err) => {
        this.actioning.set(false);
        this.toast.show(err.message || 'Помилка виконання дії', 'error');
      },
    });
  }

  revoke(): void {
    this.actioning.set(true);
    this.workersApi.revoke(this.route.snapshot.paramMap.get('id') || '').subscribe({
      next: () => {
        this.actioning.set(false);
        this.toast.show('Вузол відкликано', 'success');
        this.router.navigate([this.routePrefix + '/workers']);
      },
      error: (err) => {
        this.actioning.set(false);
        this.toast.show(err.message || 'Помилка відкликання', 'error');
      },
    });
  }
}
