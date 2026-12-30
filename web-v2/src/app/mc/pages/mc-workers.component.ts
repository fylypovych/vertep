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
import { Worker, RegistrationTokenResponse, NodeActionPayload } from '../../core/models';
import { percentLabel, nodePlacementLabel, runtimeStatusLabel, workerStatusLabel } from '../../core/presentation';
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
    <div class="panel-page space-y-4 min-w-0" data-testid="workers-page">
      <div class="panel-page-heading flex flex-wrap items-center justify-between gap-2">
        <p class="text-sm text-muted-foreground">{{ 'Топологія та поточний стан вузлів' | t }}</p>
        <button (click)="openWizard()" [disabled]="!policy.can('update_worker').allowed" data-testid="create-worker-button" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">
          {{ 'Додати вузол' | t }}
        </button>
      </div>

      @if (workersState.ready()) {
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="worker-summary">
          @for (stat of workerSummary(); track stat.label) {
            <section class="bg-card rounded-xl border border-border p-3">
              <p class="text-xs text-muted-foreground">{{ stat.label | t }}</p>
              <p class="text-2xl font-bold mt-1" [class.text-warning]="stat.warning">{{ stat.count }}</p>
            </section>
          }
        </div>
        <section class="bg-card rounded-xl border border-border p-3 min-w-0" aria-labelledby="node-topology-title">
          <h2 id="node-topology-title" class="font-semibold mb-3">{{ 'Топологія вузлів' | t }}</h2>
          <div data-testid="node-topology">
            <div class="inline-block max-w-full rounded-lg border border-border bg-secondary p-3">
              <h3 class="text-sm font-medium">CORE</h3>
              @for (node of localNodes(); track node.node_id) {
                <a class="block text-sm py-1 text-primary break-words hover:underline" [routerLink]="[routePrefix + '/workers', node.node_id]">{{ node.node_name }} · {{ nodeStatusLabel(node.status) | t }}</a>
              }
            </div>
            <!-- A solid line is a live connection, a dashed one leads to a node that does not answer. -->
            <ul class="topology-links ml-6" [attr.aria-label]="'Воркери' | t">
              @for (node of remoteNodes(); track node.node_id) {
                <li [class.topology-lost]="!isAvailable(node)">
                  <a class="inline-block max-w-full bg-card rounded-lg border border-border px-3 py-2 text-sm break-words hover:text-primary" [routerLink]="[routePrefix + '/workers', node.node_id]">
                    <strong>{{ node.node_name }}</strong><br><span class="text-xs text-muted-foreground">{{ nodeStatusLabel(node.status) | t }}</span>
                  </a>
                </li>
              } @empty { <li class="topology-lost"><p class="text-xs text-muted-foreground">{{ 'Немає підключених вузлів' | t }}</p></li> }
            </ul>
          </div>
        </section>
      }
      <div class="panel-page-filters bg-card border border-border rounded-xl p-3 flex flex-wrap gap-3 items-center">
        <input [ngModel]="search" (ngModelChange)="search = $event; page = 1" data-testid="workers-search" [attr.aria-label]="'Пошук за назвою або ID' | t" placeholder="{{ 'Пошук за назвою або ID...' | t }}" class="min-w-0 w-full max-w-sm px-3 py-2 border border-border bg-background rounded-lg focus:outline-none focus:ring-2 focus:ring-primary text-sm">
        <div role="group" [attr.aria-label]="'Статус' | t" class="flex flex-wrap gap-1">
          @for (option of statusOptions; track option.value) {
            <button type="button" class="rounded-lg border border-border px-3 py-1.5 text-sm" [class.bg-primary]="statusFilter === option.value" [class.text-primary-foreground]="statusFilter === option.value" [attr.aria-pressed]="statusFilter === option.value" (click)="statusFilter = option.value; page = 1">{{ option.label | t }}</button>
          }
        </div>
      </div>

      @if (workersState.loading()) {
        <app-loading-state />
      } @else if (workersState.failed()) {
        <app-error-state [message]="workersState.error()!" (retry)="loadWorkers()" />
      } @else {
        <div class="panel-page-table overflow-x-auto rounded-xl border border-border bg-card">
          <table role="table" class="panel-list-table w-full text-sm text-left" data-testid="workers-table">
            <thead role="rowgroup" class="text-xs text-muted-foreground uppercase bg-secondary">
              <tr role="row">
                <th role="columnheader" class="px-4 py-3">{{ 'Назва' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Тип вузла' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Можливості' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Середовище виконання' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Статус' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Навантаження' | t }}</th>
                <th role="columnheader" class="px-4 py-3">{{ 'Дії' | t }}</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
               @for (worker of pagedWorkers; track worker.node_id) {
                 <tr role="row" class="border-t border-border">
                   <td role="cell" [attr.data-label]="'Назва' | t" class="px-4 py-3">
                     <a [routerLink]="[routePrefix + '/workers', worker.node_id]" class="font-medium text-foreground hover:text-primary">{{ worker.node_name }}</a>
                     <div class="text-xs text-muted-foreground">{{ worker.node_id }}</div>
                   </td>
                  <td role="cell" [attr.data-label]="'Тип вузла' | t" class="px-4 py-3">{{ (nodePlacementLabel(worker.is_core_local)) | t }}</td>
                  <td role="cell" [attr.data-label]="'Можливості' | t" class="px-4 py-3 text-xs text-muted-foreground">{{ worker.capabilities ? worker.capabilities.join(', ') : '-' }}</td>
                  <td role="cell" data-label="Runtime" class="px-4 py-3">
                    <span class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium"
                      [class.bg-accent]="runtimeStatusLabel(worker.runtime_status) === 'Готовий'"
                      [class.text-success]="runtimeStatusLabel(worker.runtime_status) === 'Готовий'"
                      [class.bg-accent]="runtimeStatusLabel(worker.runtime_status) === 'Очікує self-test'"
                      [class.text-warning]="runtimeStatusLabel(worker.runtime_status) === 'Очікує self-test'"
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
                      [class.text-success]="['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                      [class.bg-muted]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                      [class.text-muted-foreground]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)">
                      <span class="w-1.5 h-1.5 rounded-full"
                        [class.bg-accent0]="['READY', 'ONLINE', 'FREE'].includes(worker.status)"
                        [class.bg-secondary]="!['READY', 'ONLINE', 'FREE'].includes(worker.status)"></span>
                      {{ (nodeStatusLabel(worker.status)) | t }}
                    </span>
                    @if (worker.compatibility_issue) {
                      <div class="text-xs text-destructive mt-0.5" [attr.data-testid]="'worker-compatibility-' + worker.node_id">{{ worker.compatibility_issue }}</div>
                    }
                  </td>
                  <td role="cell" [attr.data-label]="'Навантаження' | t" class="px-4 py-3">{{ nodeLoad(worker) | t }}{{ worker.temperature != null ? ' · ' + worker.temperature + '°C' : '' }}</td>
                  <td role="cell" [attr.data-label]="'Дії' | t" class="px-4 py-3">
                    <a [routerLink]="[routePrefix + '/workers', worker.node_id]"
                       class="text-primary hover:underline text-sm font-medium mr-2">{{ 'Налаштування' | t }}</a>
                    <button (click)="openActions(worker)" [disabled]="!policy.can('update_worker').allowed" class="text-primary hover:underline text-sm font-medium mr-2">{{ 'Дії з вузлом' | t }}</button>
                    @if (worker.is_core_local === false) {
                      <button (click)="deleteWorker(worker)" [disabled]="!policy.can('update_worker').allowed" class="text-destructive hover:underline text-sm font-medium">{{ 'Видалити' | t }}</button>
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
    <div *ngIf="showWizard" data-testid="worker-wizard-modal" class="fixed inset-0 bg-black/50 flex items-center justify-center z-50 overflow-y-auto" role="dialog" aria-modal="true" aria-labelledby="worker-enrollment-title">
      <div class="bg-card border border-border rounded-xl p-4 sm:p-6 w-full max-w-xl mx-4 max-h-[90dvh] overflow-y-auto">
        <h3 id="worker-enrollment-title" class="text-lg font-semibold text-foreground mb-4">{{ 'Додати вузол' | t }}</h3>
        <ol class="grid grid-cols-1 sm:grid-cols-3 gap-2 mb-4 text-xs text-muted-foreground">
          <li class="rounded-lg bg-secondary border border-border p-2" [class.text-primary]="!tokenResult()">1 · {{ 'Вибір параметрів' | t }}</li>
          <li class="rounded-lg bg-secondary border border-border p-2" [class.text-primary]="!!tokenResult()">2 · {{ 'Встановлення' | t }}</li>
          <li class="rounded-lg bg-secondary border border-border p-2">3 · {{ 'Перевірка' | t }}</li>
        </ol>

        @if (addingLab()) {
          <app-lab-connection [showPanelSettings]="false" />
          <div class="flex justify-end gap-3 mt-4">
            <button type="button" class="text-success" (click)="addingLab.set(false)">{{ 'Назад' | t }}</button>
            <button type="button" (click)="closeWizard()">{{ 'Закрити' | t }}</button>
          </div>
        } @else if (!tokenResult()) {
          <div class="space-y-4">
            <p class="text-sm" data-testid="worker-enrollment-type">{{ 'Універсальний вузол' | t }}</p>
            @if (policy.can('update_settings').allowed) {
              <button type="button" class="text-success" (click)="addingLab.set(true)" data-testid="add-installed-lab">
                {{ 'Підключити встановлену LAB' | t }}
              </button>
            }
            <div class="flex justify-end gap-2 mt-6">
              <button (click)="showWizard = false" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Скасувати' | t }}</button>
              <button (click)="generateToken()" [disabled]="creating" data-testid="generate-token-button" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">{{ (creating ? 'Генерація...' : 'Згенерувати токен') | t }}</button>
            </div>
          </div>
        } @else {
          <div class="space-y-3">
            <p class="text-sm text-foreground">{{ 'На новому сервері виконайте команду встановлення:' | t }}</p>
            <div class="flex items-start gap-2 rounded-lg bg-secondary p-3">
              <code class="min-w-0 flex-1 break-all text-xs" data-testid="node-install-command">{{ installCommand }}</code>
              <button type="button" class="shrink-0 rounded-lg border border-border bg-card px-2 py-1 text-xs hover:bg-accent" data-testid="copy-install-command" (click)="copy(installCommand)">{{ 'Копіювати' | t }}</button>
            </div>
            <p class="text-sm text-foreground">{{ 'У майстрі, що відкриється на ньому, виберіть «Приєднати вузол» і введіть адресу CORE, його сертифікат і токен.' | t }}</p>
            <p class="text-sm text-foreground">{{ 'Використовуйте ці дані для реєстрації вузла:' | t }}</p>
            <p class="text-sm">{{ 'Після приєднання знайдіть свій вузол за іменем або ID у списку вузлів.' | t }}</p>
            <div class="bg-secondary rounded-lg p-3 text-xs space-y-1 break-all" data-testid="token-display">
              <p><span class="font-medium">{{ 'Токен:' | t }}</span> {{ tokenResult()!.token }}</p>
              <p><span class="font-medium">{{ 'Діє до:' | t }}</span> {{ tokenResult()!.expires_at | vertepDate }}</p>

              <p><span class="font-medium">Core URL:</span> {{ locationOrigin }}</p>
            </div>
            <div class="flex flex-wrap gap-2">
              <button type="button" class="rounded-lg border border-border px-2 py-1 text-xs hover:bg-accent" data-testid="copy-token" (click)="copy(tokenResult()!.token)">{{ 'Копіювати токен' | t }}</button>
              <button type="button" class="rounded-lg border border-border px-2 py-1 text-xs hover:bg-accent" (click)="copy(locationOrigin)">{{ 'Копіювати адресу CORE' | t }}</button>
            </div>
            <div class="flex justify-end gap-2 mt-6">
              <button (click)="showWizard = false" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Закрити' | t }}</button>
              <button (click)="closeWizard()" data-testid="refresh-workers-after-enrollment" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg text-sm">{{ 'Оновити список вузлів' | t }}</button>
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
            <label class="block text-sm font-medium text-foreground mb-1">{{ 'Дія' | t }}</label>
            <select [(ngModel)]="workerAction" class="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-primary">
              <option value="">{{ 'Обрати дію...' | t }}</option>
              <option value="drain">{{ 'Завершити поточні завдання' | t }}</option>
              <option value="disable">{{ 'Вимкнути' | t }}</option>
              <option value="enable">{{ 'Увімкнути' | t }}</option>
              <option value="restart">{{ 'Перезапустити' | t }}</option>
            </select>
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-6">
          <button (click)="showActions = false" class="px-4 py-2 text-muted-foreground hover:text-foreground text-sm font-medium">{{ 'Закрити' | t }}</button>
          <button (click)="applyAction()" [disabled]="actioning || !workerAction" class="px-4 py-2 bg-primary text-primary-foreground rounded-lg hover:opacity-90 text-sm font-medium disabled:opacity-50">{{ (actioning ? 'Застосування...' : 'Застосувати') | t }}</button>
        </div>
      </div>
    </div>
  `,
  styles: `
    .topology-links { --line: hsl(var(--success)); }
    .topology-links li { position: relative; padding: 0.75rem 0 0 2rem; }
    .topology-links li::before { content: ''; position: absolute; left: 0; top: 0; height: 100%; border-left: 2px solid hsl(var(--border)); }
    .topology-links li:last-child::before { height: calc(50% + 0.375rem); }
    .topology-links li::after { content: ''; position: absolute; left: 0; top: calc(50% + 0.375rem); width: 2rem; border-top: 2px solid var(--line); }
    .topology-links li.topology-lost::after { border-top: 2px dashed hsl(var(--muted-foreground)); }
  `,
})
export class McWorkersComponent implements OnInit {
  workersState = new RemoteState<Worker[]>([]);
  workers = this.workersState.data;
  error = signal<string | null>(null);
  showWizard = false;
  addingLab = signal(false);
  showActions = false;
  selectedWorker: Worker | null = null;
  creating = false;
  actioning = false;
  workerAction = '';
  search = '';
  statusFilter = 'all';
  readonly statusOptions = [
    {value:'all',label:'Усі'}, {value:'available',label:'У мережі'}, {value:'attention',label:'Потребують уваги'},
  ];
  isAvailable(node: Worker): boolean {
    return ['READY','ONLINE','FREE','BUSY','DRAINING','SELF_TESTING','UPDATING','RECOVERING'].includes(node.status);
  }
  localNodes(): Worker[] { return this.workers().filter(w => w.is_core_local === true); }
  remoteNodes(): Worker[] { return this.workers().filter(w => w.is_core_local !== true); }
  workerSummary() {
    const workers = this.workers();
    const available = workers.filter(w => this.isAvailable(w)).length;
    return [
      {label:'Усього',count:workers.length,warning:false},
      {label:'У мережі',count:available,warning:false},
      {label:'Потребують уваги',count:workers.length - available,warning:workers.length > available},
    ];
  }
  page = 1;
  pageSize = 10;
  tokenResult = signal<RegistrationTokenResponse | null>(null);
  locationOrigin = window.location.origin;
  /** The signed installer of docs/installation.md; the token is typed in the wizard, never put in a command. */
  readonly installCommand = 'curl -fsSL https://raw.githubusercontent.com/fylypovych/vertep/main/bootstrap.sh | sudo bash';

  async copy(value: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(value);
      this.toast.show('Скопійовано', 'success');
    } catch {
      this.toast.show('Не вдалося скопіювати. Виділіть текст і скопіюйте вручну.', 'error');
    }
  }
  private pollTimer: Subscription | null = null;
  private pollingInterval = 5000;

  constructor(private workersApi: WorkersApiService, private toast: ToastService, private confirm: ConfirmService, readonly policy: PolicyService, private changeDetector: ChangeDetectorRef) {}

  ngOnInit(): void {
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
    const list = this.workers().filter(w => this.statusFilter === 'all' || (this.statusFilter === 'available' ? this.isAvailable(w) : !this.isAvailable(w)));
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
    this.workersState.run(() => this.workersApi.list(), 'Не вдалося завантажити воркери');
  }

  nodePlacementLabel = nodePlacementLabel;
  nodeStatusLabel(status: string): string { return workerStatusLabel(status); }
  runtimeStatusLabel(runtimeStatus: string | undefined): string { return runtimeStatusLabel(runtimeStatus); }
  nodeLoad(worker: Worker): string {
    const value = worker.gpu_load ?? worker.cpu_load;
    return percentLabel(value) ?? 'Немає даних';
  }

  openWizard(): void {
    this.addingLab.set(false);
    this.tokenResult.set(null);
    this.showWizard = true;
  }

  closeWizard(): void {
    this.showWizard = false;
    this.tokenResult.set(null);
    this.loadWorkers();
  }

  generateToken(): void {
    if (!this.policy.can('update_worker').allowed) return;
    this.creating = true;
    this.workersApi.generateToken().subscribe({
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

  openActions(worker: Worker): void {
    this.selectedWorker = worker;
    this.workerAction = '';
    this.showActions = true;
  }

  applyAction(): void {
    if (!this.selectedWorker || !this.workerAction || !this.policy.can('update_worker').allowed) return;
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
    if (!this.policy.can('update_worker').allowed) return;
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
