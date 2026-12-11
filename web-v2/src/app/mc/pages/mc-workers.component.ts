import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { ChangeDetectorRef, Component, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { Subscription, timer } from 'rxjs';
import { WorkersApiService } from '../../core/api/workers.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { Worker, RegistrationTokenResponse, NodeActionPayload, WizardState } from '../../core/models';
import { percentLabel, roleLabel, runtimeStatusLabel, workerStatusLabel } from '../../core/presentation';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { LabConnectionComponent } from '../../lab/lab-connection.component';
import { RemoteState } from '../../core/state/remote-state';

@Component({
  selector: 'app-mc-workers',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe, LoadingStateComponent, ErrorStateComponent, LabConnectionComponent],
  template: `
    <div class="panel-page bg-card rounded-xl border border-border p-5" data-testid="workers-page">
      <div class="panel-page-heading flex items-center justify-between mb-4">
        <h3 class="text-lg font-semibold text-foreground">{{ 'Вузли Vertep' | t }}</h3>
        <button (click)="openWizard()" [disabled]="!policy.can('update_worker').allowed" data-testid="create-worker-button" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">
          {{ 'Додати вузол' | t }}
        </button>
      </div>

      <div class="panel-page-filters mb-4">
        <input [(ngModel)]="search" data-testid="workers-search" placeholder="{{ 'Пошук за назвою або ID...' | t }}" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500 text-sm">
      </div>

      @if (workersState.loading()) {
        <app-loading-state />
      } @else if (workersState.failed()) {
        <app-error-state [message]="workersState.error()!" (retry)="loadWorkers()" />
      } @else {
        <div class="panel-page-table overflow-x-auto">
          <table role="table" class="panel-list-table w-full text-sm text-left" data-testid="workers-table">
            <thead role="rowgroup" class="text-xs text-muted-foreground uppercase bg-slate-50">
              <tr role="row">
                <th role="columnheader" class="px-4 py-3">{{ 'Назва' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Тип вузла' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Можливості' | t }}</th>
                <th role="columnheader" class="px-4 py-3">Runtime</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Статус' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Навантаження' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Дії' | t }}</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
               @for (worker of pagedWorkers; track worker.node_id) {
                 <tr role="row" class="border-t border-slate-100">
                   <td role="cell" [attr.data-label]="'Назва' | t" class="px-4 py-3">
                     <a [routerLink]="[routePrefix + '/workers', worker.node_id]" class="font-medium text-foreground hover:text-primary">{{ worker.node_name }}</a>
                     <div class="text-xs text-muted-foreground">{{ worker.node_id }}</div>
                   </td>
                  <td role="cell" [attr.data-label]="'Тип вузла' | t" class="px-4 py-3">{{ (nodeRoleLabel(worker.role)) | t }}</td>
                  <td role="cell" [attr.data-label]="'Можливості' | t" class="px-4 py-3 text-xs text-muted-foreground">{{ worker.capabilities ? worker.capabilities.join(', ') : '-' }}</td>
                  <td role="cell" data-label="Runtime" class="px-4 py-3">
                    <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
                      [class.bg-accent]="runtimeStatusLabel(worker.runtime_status) === 'Готовий'"
                      [class.text-emerald-700]="runtimeStatusLabel(worker.runtime_status) === 'Готовий'"
                      [class.bg-accent]="runtimeStatusLabel(worker.runtime_status) === 'Очікує self-test'"
                      [class.text-amber-700]="runtimeStatusLabel(worker.runtime_status) === 'Очікує self-test'"
                      [class.bg-muted]="!['Готовий', 'Очікує self-test'].includes(runtimeStatusLabel(worker.runtime_status))"
                      [class.text-muted-foreground]="!['Готовий', 'Очікує self-test'].includes(runtimeStatusLabel(worker.runtime_status))"
                      [attr.data-testid]="'worker-runtime-status-' + worker.node_id">
                      {{ (runtimeStatusLabel(worker.runtime_status)) | t }}
                    </span>
                    @if (worker.last_self_test_at) {
                      <div class="text-xs text-muted-foreground mt-0.5">self-test: {{ worker.last_self_test_at | vertepDate }}</div>
                    }
                  </td>
                  <td role="cell" [attr.data-label]="'Статус' | t" class="px-4 py-3">
                    <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
                      [class.bg-accent]="['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                      [class.text-emerald-700]="['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                      [class.bg-muted]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                      [class.text-muted-foreground]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)">
                      <span class="w-1.5 h-1.5 rounded-full"
                        [class.bg-accent0]="['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                        [class.bg-slate-400]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)"></span>
                      {{ (nodeStatusLabel(worker.status)) | t }}
                    </span>
                    @if (worker.compatibility_issue) {
                      <div class="text-xs text-destructive mt-0.5" [attr.data-testid]="'worker-compatibility-' + worker.node_id">{{ worker.compatibility_issue }}</div>
                    }
                  </td>
                  <td role="cell" [attr.data-label]="'Навантаження' | t" class="px-4 py-3">{{ nodeLoad(worker) | t }}{{ worker.temperature != null ? ' · ' + worker.temperature + '°C' : '' }}</td>
                  <td role="cell" [attr.data-label]="'Дії' | t" class="px-4 py-3">
                    <a [routerLink]="[routePrefix + '/workers', worker.node_id]"
                       class="text-primary hover:text-emerald-700 text-sm font-medium mr-2">{{ 'Налаштування' | t }}</a>
                    <button (click)="openActions(worker)" class="text-primary hover:text-emerald-700 text-sm font-medium mr-2">{{ 'Дії з вузлом' | t }}</button>
                    @if (worker.role !== 'core') {
                      <button (click)="deleteWorker(worker)" class="text-destructive hover:text-red-700 text-sm font-medium">{{ 'Видалити' | t }}</button>
                    }
                  </td>
                </tr>
              } @empty {
                <tr role="row"><td role="cell" colspan="7" class="px-4 py-6 text-center text-muted-foreground" data-testid="workers-empty">{{ 'Воркерів не знайдено' | t }}</td></tr>
              }
            </tbody>
          </table>
        </div>
        @if (pages > 1) {
          <div class="flex items-center justify-between mt-4">
            <button (click)="prevPage()" [disabled]="page === 1" class="px-3 py-1.5 text-sm border border-border rounded-lg disabled:opacity-50">{{ 'Назад' | t }}</button>
            <span class="text-sm text-muted-foreground">{{ 'Сторінка' | t }} {{ page }} {{ 'з' | t }} {{ pages }}</span>
            <button (click)="nextPage()" [disabled]="page === pages" class="px-3 py-1.5 text-sm border border-border rounded-lg disabled:opacity-50">{{ 'Вперед' | t }}</button>
          </div>
        }
      }
    </div>

    <!-- Worker Onboarding Wizard -->
    <div *ngIf="showWizard" data-testid="worker-wizard-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
      <div class="bg-card rounded-xl p-6 w-full max-w-md mx-4">
        <h3 class="text-lg font-semibold text-foreground mb-4">{{ 'Додати вузол' | t }}</h3>

        @if (addingLab()) {
          <app-lab-connection [showPanelSettings]="false" />
          <div class="flex justify-end gap-3 mt-4">
            <button type="button" class="text-emerald-700" (click)="addingLab.set(false)">{{ 'Назад' | t }}</button>
            <button type="button" (click)="closeWizard()">{{ 'Закрити' | t }}</button>
          </div>
        } @else if (!tokenResult()) {
          <div class="space-y-4">
            <div>
              <select [(ngModel)]="wizard.role" data-testid="worker-role-select" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="worker">{{ 'Універсальний вузол' | t }}</option>
              </select>
            </div>
            @if (policy.can('update_settings').allowed) {
              <button type="button" class="text-emerald-700" (click)="addingLab.set(true)" data-testid="add-installed-lab">
                {{ 'Підключити встановлену LAB' | t }}
              </button>
            }
            <div class="flex justify-end gap-2 mt-6">
              <button (click)="showWizard = false" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Скасувати' | t }}</button>
              <button (click)="generateToken()" [disabled]="creating" data-testid="generate-token-button" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">{{ (creating ? 'Генерація...' : 'Згенерувати токен') | t }}</button>
            </div>
          </div>
        } @else if (pollingNode()) {
          <div class="space-y-3">
            <p class="text-sm text-slate-700">{{ (onboardingStatus()) | t }}</p>
            <div class="flex items-center gap-3">
              <div class="w-5 h-5 border-2 border-emerald-500 border-t-transparent rounded-full animate-spin"></div>
              <span class="text-sm text-muted-foreground">{{ 'Перевірка /api/nodes' | t }}</span>
            </div>
            <div class="bg-slate-50 rounded-lg p-3 text-xs space-y-1" data-testid="token-display">
              <p><span class="font-medium">{{ 'Токен:' | t }}</span> {{ tokenResult()!.token }}</p>
              <p><span class="font-medium">{{ 'Діє до:' | t }}</span> {{ tokenResult()!.expires_at | vertepDate }}</p>
              <p><span class="font-medium">{{ 'Тип вузла' | t }}</span> {{ nodeRoleLabel(tokenResult()!.role) | t }}</p>
            </div>
          </div>
        } @else if (registeredNode()) {
          <div class="space-y-3">
            <h4 class="text-sm font-medium text-emerald-900">{{ 'Вузол зареєстровано' | t }}</h4>
            <div class="bg-slate-50 rounded-lg p-3 text-xs space-y-1" data-testid="token-display">
              <p><span class="font-medium">ID:</span> {{ registeredNode()!.node_id }}</p>
              <p><span class="font-medium">{{ 'Назва:' | t }}</span> {{ registeredNode()!.node_name }}</p>
              <p><span class="font-medium">{{ 'Тип вузла' | t }}</span> {{ nodeRoleLabel(registeredNode()!.role) | t }}</p>
              <p><span class="font-medium">{{ 'Статус:' | t }}</span> {{ (registeredNode()!.status) | t }}</p>
            </div>
            <div class="flex justify-end gap-2 mt-6">
              <button (click)="closeWizard()" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Закрити' | t }}</button>
            </div>
          </div>
        } @else {
          <div class="space-y-3">
            <p class="text-sm text-slate-700">{{ 'Використовуйте ці дані для реєстрації вузла:' | t }}</p>
            <div class="bg-slate-50 rounded-lg p-3 text-xs space-y-1" data-testid="token-display">
              <p><span class="font-medium">{{ 'Токен:' | t }}</span> {{ tokenResult()!.token }}</p>
              <p><span class="font-medium">{{ 'Діє до:' | t }}</span> {{ tokenResult()!.expires_at | vertepDate }}</p>
              <p><span class="font-medium">{{ 'Тип вузла' | t }}</span> {{ nodeRoleLabel(tokenResult()!.role) | t }}</p>
              <p><span class="font-medium">Core URL:</span> {{ locationOrigin }}</p>
            </div>
            <div class="flex justify-end gap-2 mt-6">
              <button (click)="showWizard = false" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Закрити' | t }}</button>
              <button (click)="startPolling()" [disabled]="polling" class="px-4 py-2 bg-blue-600 text-primary-foreground rounded-lg hover:bg-blue-700 text-sm font-medium disabled:opacity-50">{{ (polling ? 'Очікування...' : 'Перевірити статус') | t }}</button>
            </div>
          </div>
        }
      </div>
    </div>

    <div *ngIf="showActions" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
         role="dialog" aria-modal="true" aria-labelledby="worker-actions-title">
      <div class="bg-card rounded-xl p-6 w-full max-w-md mx-4">
        <h3 id="worker-actions-title" class="text-lg font-semibold text-foreground mb-4">{{ 'Дії з вузлом' | t }} · {{ selectedWorker?.node_name }}</h3>
        <div class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Дія' | t }}</label>
            <select [(ngModel)]="workerAction" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
              <option value="">{{ 'Обрати дію...' | t }}</option>
              <option value="drain">{{ 'Завершити поточні завдання' | t }}</option>
              <option value="disable">{{ 'Вимкнути' | t }}</option>
              <option value="enable">{{ 'Увімкнути' | t }}</option>
              <option value="restart">{{ 'Перезапустити' | t }}</option>
            </select>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button (click)="showActions = false" class="px-4 py-2 text-muted-foreground hover:text-slate-800 text-sm font-medium">{{ 'Закрити' | t }}</button>
          <button (click)="applyAction()" [disabled]="actioning || !workerAction" class="px-4 py-2 bg-emerald-600 text-primary-foreground rounded-lg hover:bg-emerald-700 text-sm font-medium disabled:opacity-50">{{ (actioning ? 'Застосування...' : 'Застосувати') | t }}</button>
        </div>
      </div>
    </div>
  `,
})
export class McWorkersComponent implements OnInit {
  workers = signal<Worker[]>([]);
  workersState = new RemoteState<Worker[] | undefined>(undefined);
  loading = signal(false);
  error = signal<string | null>(null);
  showWizard = false;
  addingLab = signal(false);
  showActions = false;
  selectedWorker: Worker | null = null;
  creating = false;
  actioning = false;
  wizard: WizardState = { role: 'worker' };
  workerAction = '';
  search = '';
  page = 1;
  pageSize = 10;
  tokenResult = signal<RegistrationTokenResponse | null>(null);
  pollingNode = signal(false);
  registeredNode = signal<Worker | null>(null);
  polling = false;
  locationOrigin = window.location.origin;
  onboardingStatus = signal('Очікування реєстрації вузла...');
  private knownNodeIds = new Set<string>();
  private pollTimer: Subscription | null = null;
  private pollingInterval = 5000;

  constructor(private workersApi: WorkersApiService, private toast: ToastService, private confirm: ConfirmService, readonly policy: PolicyService, private changeDetector: ChangeDetectorRef) {}

  ngOnInit(): void {
    this.loadWorkers();
    this.startAutoPolling();
  }

  ngOnDestroy(): void {
    this.stopAutoPolling();
  }

  private startAutoPolling(): void {
    this.stopAutoPolling();
    this.pollTimer = timer(0, this.pollingInterval).subscribe(() => {
      if (!this.showWizard) {
        this.loadWorkers();
      }
    });
  }

  private stopAutoPolling(): void {
    if (this.pollTimer) {
      this.pollTimer.unsubscribe();
      this.pollTimer = null;
    }
  }

  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }

  get filteredWorkers(): Worker[] {
    const list = this.workers();
    if (!this.search.trim()) return list;
    const term = this.search.toLowerCase();
    return list.filter(w =>
      (w.node_name || '').toLowerCase().includes(term) ||
      (w.node_id || '').toLowerCase().includes(term)
    );
  }

  get pagedWorkers(): Worker[] {
    const start = (this.page - 1) * this.pageSize;
    return this.filteredWorkers.slice(start, start + this.pageSize);
  }

  get pages(): number {
    return Math.max(1, Math.ceil(this.filteredWorkers.length / this.pageSize));
  }

  loadWorkers(): void {
    this.workersState.run(() => this.workersApi.list().toPromise(), 'Не вдалося завантажити воркери');
    this.loading.set(true);
    this.error.set(null);
    this.workersApi.list().subscribe({
      next: (workers) => { this.workers.set(workers); this.loading.set(false); },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  nodeRoleLabel(role: string): string { return roleLabel(role); }
  nodeStatusLabel(status: string): string { return workerStatusLabel(status); }
  runtimeStatusLabel(runtimeStatus: string | undefined): string { return runtimeStatusLabel(runtimeStatus); }
  nodeLoad(worker: Worker): string {
    const value = worker.gpu_load ?? worker.cpu_load;
    return percentLabel(value) ?? 'Немає даних';
  }

  openWizard(): void {
    this.addingLab.set(false);
    this.wizard = { role: 'worker' };
    this.tokenResult.set(null);
    this.pollingNode.set(false);
    this.registeredNode.set(null);
    this.knownNodeIds = new Set(this.workers().map(item => item.node_id));
    this.onboardingStatus.set('Очікування реєстрації вузла...');
    this.showWizard = true;
  }

  closeWizard(): void {
    this.showWizard = false;
    this.tokenResult.set(null);
    this.pollingNode.set(false);
    this.registeredNode.set(null);
    this.loadWorkers();
  }

  generateToken(): void {
    if (!this.policy.can('update_worker').allowed) return;
    if (!this.wizard.role) return;
    this.creating = true;
    this.workersApi.generateToken(this.wizard.role).subscribe({
      next: (token) => {
        this.tokenResult.set(token);
        this.creating = false;
        this.toast.show('Токен згенеровано', 'success');
      },
      error: (err) => {
        this.error.set(err.message);
        this.creating = false;
        this.toast.show(err.message || 'Помилка генерації токена', 'error');
        this.changeDetector.markForCheck();
      },
    });
  }

  startPolling(): void {
    this.polling = true;
    this.pollingNode.set(true);
    const token = this.tokenResult();
    if (!token) return;

    const maxAttempts = 12;
    let attempts = 0;
    const interval = setInterval(() => {
      attempts++;
        this.workersApi.nodes().subscribe({
        next: (nodes) => {
          const found = nodes.find(n => !this.knownNodeIds.has(n.node_id) && n.role === token.role);
          if (found?.certificate_serial && found.status === 'SELF_TESTING') {
            this.onboardingStatus.set('Сертифікат видано. Виконується self-test...');
          } else if (found?.certificate_serial) {
            this.onboardingStatus.set('Вузол зареєстровано, сертифікат видано. Очікування self-test...');
          } else if (found) {
            this.onboardingStatus.set('Вузол зареєстровано. Очікування сертифіката...');
          }
          if (found && (found.status === 'READY' || found.status === 'ONLINE')) {
            clearInterval(interval);
            this.registeredNode.set(found);
            this.pollingNode.set(false);
            this.polling = false;
            this.toast.show('Вузол зареєстровано', 'success');
          } else if (attempts >= maxAttempts) {
            clearInterval(interval);
            this.pollingNode.set(false);
            this.polling = false;
            this.toast.show('Таймаут очікування реєстрації', 'error');
          }
        },
        error: () => {
          if (attempts >= maxAttempts) {
            clearInterval(interval);
            this.pollingNode.set(false);
            this.polling = false;
          }
        },
      });
    }, 5000);
  }

  openActions(worker: Worker): void {
    this.selectedWorker = worker;
    this.workerAction = '';
    this.showActions = true;
  }

  applyAction(): void {
    if (!this.selectedWorker || !this.workerAction) return;
    this.actioning = true;
    this.workersApi.action(this.selectedWorker.node_id, { action: this.workerAction as NodeActionPayload['action'] }).subscribe({
      next: () => {
        this.actioning = false;
        this.showActions = false;
        this.loadWorkers();
        this.toast.show('Дію застосовано', 'success');
      },
      error: (err) => {
        this.error.set(err.message);
        this.actioning = false;
        this.toast.show(err.message || 'Помилка дії', 'error');
      },
    });
  }

  deleteWorker(worker: Worker): void {
    this.confirm.confirm({ title: 'Видалити вузол', message: `Ви впевнені, що хочете відкликати ${worker.node_name}?` }).subscribe((ok) => {
      if (!ok) return;
      this.workersApi.revoke(worker.node_id).subscribe({
        next: () => {
          this.loadWorkers();
          this.toast.show('Вузол відкликано', 'success');
        },
        error: (err) => this.toast.show(err.message || 'Помилка відкликання', 'error'),
      });
    });
  }

  prevPage(): void {
    if (this.page > 1) this.page--;
  }

  nextPage(): void {
    if (this.page < this.pages) this.page++;
  }
}
