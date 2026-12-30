import { Component, ChangeDetectionStrategy, computed, inject, signal } from '@angular/core';
import { TPipe } from '../../core/i18n/t.pipe';
import { CommonModule } from '@angular/common';
import { RouterModule } from '@angular/router';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { OperationsApiService } from '../../core/api/operations.api';
import { Alert } from '../../core/models';
import { WorkerDetailController } from '../../worker-detail/worker-detail.controller';

@Component({
  selector: 'app-mc-worker-detail',
  standalone: true,
  imports: [TPipe, CommonModule, RouterModule, VertepDatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="grid gap-3" data-testid="worker-detail-page">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <a [routerLink]="[routePrefix + '/workers']" class="text-success hover:underline text-sm font-medium">{{ '&larr; Назад до воркерів' | t }}</a>
        @if (node()) {
          <div class="text-right min-w-0">
            <h2 class="text-base font-semibold text-foreground break-words">{{ node()!.node_name }}</h2>
            <p class="text-xs text-muted-foreground break-all">{{ node()!.node_id }} · {{ statusLabel() | t }}</p>
          </div>
        }
      </div>

      @if (loading()) {
        <div class="animate-pulse space-y-4">
          <div class="h-6 bg-secondary rounded w-3/4"></div>
          <div class="h-4 bg-secondary rounded w-1/2"></div>
          <div class="h-64 bg-secondary rounded"></div>
        </div>
      } @else if (error()) {
        <div class="bg-destructive/10 border border-destructive rounded-xl p-4">
          <p class="text-destructive">{{ error() }}</p>
        </div>
      } @else if (node()) {
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="node-resource-summary">
          @for (stat of resourceSummary(); track stat.label) {
            <section class="bg-card rounded-xl border border-border p-3">
              <p class="text-xs text-muted-foreground">{{ stat.label }}</p>
              <p class="text-2xl font-bold mt-1">{{ percent(stat.value) }}</p>
              @if (stat.value !== null) {
                <div class="h-2 rounded-full bg-secondary overflow-hidden mt-2" role="progressbar" [attr.aria-label]="stat.label"
                     aria-valuemin="0" aria-valuemax="100" [attr.aria-valuenow]="stat.value">
                  <div class="bg-primary h-full rounded-full" [style.width.%]="stat.value"></div>
                </div>
              }
            </section>
          }
        </div>
        <nav [attr.aria-label]="'Інформація про вузол' | t" class="flex flex-wrap gap-2">
          @for (item of sections; track item.id) {
            <button type="button" class="px-3 py-1.5 rounded-lg border border-border bg-card hover:bg-secondary text-sm" (click)="goSection(item.id)">{{ item.label | t }}</button>
          }
        </nav>
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-3">
          <div class="lg:col-span-2 grid gap-3">
            @if (!node()!.revoked_at) {
              <div class="bg-card rounded-xl border border-border p-3 md:p-4" data-testid="node-capabilities-control">
                <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Керування capabilities вузла' | t }}</h3>
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  @for (capability of knownCapabilities(); track capability) {
                    <label class="flex items-center gap-2 rounded border border-border p-2 text-sm">
                      <input type="checkbox"
                             [checked]="allowedCapabilities().includes(capability)"
                             [disabled]="capabilitiesSaving() || !policy.can('update_worker').allowed"
                             (change)="toggleCapability(capability, $event)">
                      <span>{{ capability }}</span>
                    </label>
                  }
                </div>
                <button (click)="saveCapabilities()"
                        [disabled]="capabilitiesSaving() || !policy.can('update_worker').allowed"
                        class="mt-3 px-3 py-2 bg-primary text-primary-foreground rounded-lg text-sm disabled:opacity-50"
                        data-testid="node-capabilities-save">
                  {{ (capabilitiesSaving() ? 'Збереження…' : 'Зберегти capabilities') | t }}
                </button>
              </div>
            }

            <div id="node-overview" tabindex="-1" class="bg-card rounded-xl border border-border p-3 md:p-4 scroll-mt-24">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Інформація про вузол' | t }}</h3>
              <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 text-sm break-words">
                <div><dt class="text-muted-foreground">ID</dt><dd class="font-mono text-xs">{{ node()!.node_id }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Тип вузла' | t }}</dt><dd>{{ (nodeTypeLabel(node()!.is_core_local)) | t }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Статус' | t }}</dt><dd>{{ (nodeStatus(node()!.status)) | t }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Runtime статус' | t }}</dt><dd>{{ (node()!.runtime_status || '—') | t }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Runtime версія' | t }}</dt><dd>{{ node()!.runtime_version || node()!.version || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">GPU</dt><dd>{{ node()!.gpu_name || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">VRAM</dt><dd>{{ node()!.vram_mb ? (node()!.vram_mb + ' MB') : '—' }}@if (node()!.free_vram_mb) { ({{ node()!.free_vram_mb }} MB вільно) }</div>
                <div><dt class="text-muted-foreground">{{ 'CPU навантаження' | t }}</dt><dd>{{ percent(node()!.cpu_load) }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'GPU навантаження' | t }}</dt><dd>{{ percent(node()!.gpu_load) }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Температура' | t }}</dt><dd>{{ node()!.temperature != null ? (node()!.temperature + '°C') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'RAM вільно' | t }}</dt><dd>{{ node()!.ram_mb ? (node()!.ram_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Диск вільно' | t }}</dt><dd>{{ node()!.disk_free_mb ? (node()!.disk_free_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Поточна задача' | t }}</dt><dd>{{ node()!.current_task || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Поточний job' | t }}</dt><dd>{{ node()!.current_job || '—' }}</dd></div>
              </dl>
            </div>

            <div id="node-certificates" tabindex="-1" class="bg-card rounded-xl border border-border p-3 md:p-4 scroll-mt-24">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Можливості та сертифікати' | t }}</h3>
              <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 text-sm break-words">
                <div><dt class="text-muted-foreground">{{ 'Можливості' | t }}</dt><dd class="text-xs">{{ (node()!.capabilities || []).length ? node()!.capabilities.join(', ') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Перевірені можливості' | t }}</dt><dd class="text-xs">{{ (node()!.tested_capabilities || []).length ? (node()!.tested_capabilities || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Підтримувані workflow' | t }}</dt><dd class="text-xs">{{ (node()!.supported_workflows || []).length ? (node()!.supported_workflows || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Модулі' | t }}</dt><dd class="text-xs">{{ (node()!.modules || []).length ? node()!.modules!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Сервіси' | t }}</dt><dd class="text-xs">{{ (node()!.services || []).length ? node()!.services!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Серійний номер сертифіката' | t }}</dt><dd class="font-mono text-xs">{{ node()!.certificate_serial || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Сертифікат діє до' | t }}</dt><dd>{{ node()!.certificate_expires_at | vertepDate }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Покоління credentials' | t }}</dt><dd>{{ node()!.credential_generation || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Зареєстровано' | t }}</dt><dd>{{ node()!.registered_at | vertepDate }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Відкликано' | t }}</dt><dd>{{ (node()!.revoked_at || 'Ні') | t }}</dd></div>
              </dl>
            </div>

            <div class="bg-card rounded-xl border border-border p-3 md:p-4" data-testid="node-backends" id="node-backends" tabindex="-1" >
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Движки можливостей' | t }}</h3>
              @for (entry of capabilityBackends(); track entry.capability) {
                <div class="flex justify-between gap-4 py-1 text-sm"><span>{{ entry.capability }}</span><span class="font-medium">{{ entry.backend }}</span></div>
              } @empty { <p class="text-sm text-muted-foreground">{{ 'Немає даних' | t }}</p> }
            </div>

            <div id="node-selftest" tabindex="-1" class="bg-card rounded-xl border border-border p-3 md:p-4 scroll-mt-24">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Самодіагностика (self-test)' | t }}</h3>
              @if (selfTestReport(); as report) {
                <div class="space-y-2 text-sm" data-testid="node-self-test-report">
                  <p class="font-semibold">Worker: {{ report.label | t }}</p>
                  @if (report.checkedAt) {
                    <p class="text-xs text-muted-foreground">{{ 'Остання перевірка' | t }}: {{ report.checkedAt | vertepDate }}</p>
                  }
                  @if (report.reason) { <p>{{ report.reason | t }}</p> }
                  <ul class="divide-y divide-border">
                    @for (check of report.checks; track check.name) {
                      <li class="py-2">
                        <div class="flex flex-wrap justify-between gap-2"><span>{{ check.name | t }}</span><strong>{{ check.label | t }}</strong></div>
                        @if (check.reason) { <p class="text-xs text-muted-foreground">{{ check.reason | t }}</p> }
                      </li>
                    } @empty {
                      <li class="text-xs text-muted-foreground">{{ 'Окремі результати перевірок не надійшли' | t }}</li>
                    }
                  </ul>
                  <details class="text-xs text-muted-foreground" data-testid="node-self-test-technical">
                    <summary class="cursor-pointer">{{ 'Технічні деталі' | t }}</summary>
                    <pre class="mt-2 overflow-x-auto rounded bg-secondary p-2">{{ report.technical | json }}</pre>
                  </details>
                </div>
              } @else {
                <p class="text-sm text-muted-foreground">{{ 'Немає даних про самодіагностику' | t }}</p>
              }
            </div>

            <div class="bg-card rounded-xl border border-border p-3 md:p-4">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Дії з вузлом' | t }}</h3>
              <div class="grid grid-cols-2 sm:grid-cols-3 gap-2">
                @for (action of availableActions(); track action.value) {
                  <button (click)="runAction({action: action.value})"
                          [disabled]="actioning()"
                          class="px-3 py-2 text-sm border border-border rounded-lg hover:bg-secondary disabled:opacity-50">
                    {{ (action.label) | t }}
                  </button>
                }
              </div>
            </div>
          </div>

          <div class="grid gap-3">
            <div class="bg-card rounded-xl border border-border p-3 md:p-4">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Статус онлайну' | t }}</h3>
              <div class="flex items-center gap-2 mb-2">
                <span class="w-2.5 h-2.5 rounded-full"
                      [class.bg-accent0]="isOnline()"
                      [class.bg-secondary]="!isOnline()"></span>
                <span class="text-sm font-medium">{{ (statusLabel()) | t }}</span>
              </div>
              @if (heartbeatAge()) {
                <p class="text-xs text-muted-foreground">{{ 'Останній heartbeat:' | t }} {{ (heartbeatAge()) | t }} {{ 'тому' | t }}</p>
              }
              <button (click)="runAction({action: 'self-test'})"
                      [disabled]="actioning() || isBusy()"
                      data-testid="self-test-button"
                      class="mt-3 w-full px-3 py-2 text-sm bg-primary text-primary-foreground rounded-lg hover:opacity-90 disabled:opacity-50">
                    {{ 'Самодіагностика' | t }}
              </button>
            </div>

            <div id="node-alerts" tabindex="-1" class="bg-card rounded-xl border border-border p-3 md:p-4 scroll-mt-24" data-testid="node-alerts">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Алерти вузла' | t }}</h3>
              @for (alert of alerts(); track alert.id || (alert.type + alert.created_at)) {
                <div class="border-b border-border py-2 text-sm last:border-0">
                  <p class="break-words">{{ alert.message || alert.type }}</p>
                  <p class="text-xs text-muted-foreground">{{ alert.severity }}@if (alert.created_at) { · {{ alert.created_at | vertepDate }} }</p>
                </div>
              } @empty {
                <p class="text-sm text-muted-foreground">{{ (alerts() ? 'Активних алертів немає' : 'Немає даних') | t }}</p>
              }
            </div>

            <div id="node-update" tabindex="-1" class="bg-card rounded-xl border border-border p-3 md:p-4 scroll-mt-24">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Стан оновлення' | t }}</h3>
              @let state = node()?.update_state;
              @let desired = state?.desired_state;
              <dl class="text-sm space-y-1" data-testid="node-update-state">
                <div><dt class="text-muted-foreground">{{ 'Бажаний стан' | t }}</dt><dd>{{ (desired ? nodeStatus(desired) : 'Немає') | t }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Цільова версія' | t }}</dt><dd>{{ state?.update_target_version || '—' }}</dd></div>
                <div><dt class="text-muted-foreground">{{ 'Rollback версія' | t }}</dt><dd>{{ state?.rollback_target_version || '—' }}</dd></div>
              </dl>
            </div>

            <div class="bg-card rounded-xl border border-border p-3 md:p-4">
              <h3 class="text-sm font-medium text-muted-foreground mb-3">{{ 'Видалення вузла' | t }}</h3>
              <p class="text-xs text-muted-foreground mb-3">{{ 'Відклик сертифіката та видалення з реєстру.' | t }}</p>
              <button (click)="revoke()"
                      class="w-full px-3 py-2 text-sm bg-destructive text-primary-foreground rounded-lg hover:opacity-90">
                    {{ 'Відкликати' | t }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
export class McWorkerDetailComponent extends WorkerDetailController {
  readonly sections = [
    {id:'node-overview',label:'Огляд'}, {id:'node-certificates',label:'Сертифікати'},
    {id:'node-backends',label:'Движки можливостей'}, {id:'node-selftest',label:'Самодіагностика'},
    {id:'node-alerts',label:'Алерти'}, {id:'node-update',label:'Стан оновлення'},
  ];
  private readonly allAlerts = signal<Alert[] | null>(null);
  readonly alerts = computed(() => this.allAlerts()?.filter(alert =>
    alert.node_name === this.node()?.node_name && !alert.resolved_at && alert.state !== 'resolved') ?? null);
  private readonly operationsApi = inject(OperationsApiService);
  override ngOnInit(): void {
    super.ngOnInit();
    this.operationsApi.alerts().subscribe({ next: alerts => this.allAlerts.set(alerts), error: () => this.allAlerts.set(null) });
  }
  goSection(id: string): void {
    const element = document.getElementById(id);
    element?.focus({preventScroll:true});
    element?.scrollIntoView({block:'start'});
  }
  resourceSummary() {
    const node = this.node();
    const limit = (value: number | null | undefined) => value != null && Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : null;
    const vram = node?.vram_mb && node.free_vram_mb != null ? (1 - node.free_vram_mb / node.vram_mb) * 100 : null;
    return [
      {label:'CPU',value:limit(node?.cpu_load)}, {label:'GPU',value:limit(node?.gpu_load)}, {label:'VRAM',value:limit(vram)},
    ];
  }
}
