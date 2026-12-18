import { panelRoutePrefix } from '../core/services/ui-version.service';
import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, OnDestroy, signal, computed, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterModule } from '@angular/router';
import { ActivatedRoute, Router } from '@angular/router';
import { timer, Subscription } from 'rxjs';
import { WorkersApiService } from '../core/api/workers.api';
import { ToastService } from '../core/services/toast.service';
import { PolicyService } from '../core/services/policy.service';
import { NodeDetail, NodeActionPayload } from '../core/models';
import { percentLabel, workerStatusLabel } from '../core/presentation';
import { VertepDatePipe } from '../shared/vertep-date.pipe';

import { WorkerDetailController } from './worker-detail.controller';

@Component({
  selector: 'app-worker-detail',
  standalone: true,
  imports: [TPipe, CommonModule, RouterModule, VertepDatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="space-y-5" data-testid="worker-detail-page">
      <div class="flex items-center gap-4">
        <a [routerLink]="[routePrefix + '/workers']" class="text-emerald-600 hover:text-emerald-700 text-sm font-medium">{{ '&larr; Назад до воркерів' | t }}</a>
        @if (node()) {
          <h2 class="text-xl font-semibold text-slate-900">{{ node()!.node_name }}</h2>
        }
      </div>

      @if (loading()) {
        <div class="animate-pulse space-y-4">
          <div class="h-6 bg-slate-200 rounded w-3/4"></div>
          <div class="h-4 bg-slate-200 rounded w-1/2"></div>
          <div class="h-64 bg-slate-200 rounded"></div>
        </div>
      } @else if (error()) {
        <div class="bg-red-50 border border-red-200 rounded-xl p-4">
          <p class="text-red-700">{{ error() }}</p>
        </div>
      } @else if (node()) {
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
          <div class="lg:col-span-2 space-y-5">
            @if (!node()!.revoked_at) {
              <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="node-capabilities-control">
                <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Керування capabilities вузла' | t }}</h3>
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  @for (capability of knownCapabilities(); track capability) {
                    <label class="flex items-center gap-2 rounded border border-slate-200 p-2 text-sm">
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
                        class="mt-3 px-3 py-2 bg-emerald-600 text-white rounded-lg text-sm disabled:opacity-50"
                        data-testid="node-capabilities-save">
                  {{ (capabilitiesSaving() ? 'Збереження…' : 'Зберегти capabilities') | t }}
                </button>
              </div>
            }

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Інформація про вузол' | t }}</h3>
              <dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <div><dt class="text-slate-500">ID</dt><dd class="font-mono text-xs">{{ node()!.node_id }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Тип вузла' | t }}</dt><dd>{{ (nodeTypeLabel(node()!.is_core_local)) | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Статус' | t }}</dt><dd>{{ (nodeStatus(node()!.status)) | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Runtime статус' | t }}</dt><dd>{{ (node()!.runtime_status || '—') | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Runtime версія' | t }}</dt><dd>{{ node()!.runtime_version || node()!.version || '—' }}</dd></div>
                <div><dt class="text-slate-500">GPU</dt><dd>{{ node()!.gpu_name || '—' }}</dd></div>
                <div><dt class="text-slate-500">VRAM</dt><dd>{{ node()!.vram_mb ? (node()!.vram_mb + ' MB') : '—' }}@if (node()!.free_vram_mb) { ({{ node()!.free_vram_mb }} MB вільно) }</div>
                <div><dt class="text-slate-500">{{ 'CPU навантаження' | t }}</dt><dd>{{ percent(node()!.cpu_load) }}</dd></div>
                <div><dt class="text-slate-500">{{ 'GPU навантаження' | t }}</dt><dd>{{ percent(node()!.gpu_load) }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Температура' | t }}</dt><dd>{{ node()!.temperature != null ? (node()!.temperature + '°C') : '—' }}</dd></div>
                <div><dt class="text-slate-500">RAM</dt><dd>{{ node()!.ram_mb ? (node()!.ram_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Диск вільно' | t }}</dt><dd>{{ node()!.disk_free_mb ? (node()!.disk_free_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Поточна задача' | t }}</dt><dd>{{ node()!.current_task || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Поточний job' | t }}</dt><dd>{{ node()!.current_job || '—' }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Можливості та сертифікати' | t }}</h3>
              <dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <div><dt class="text-slate-500">{{ 'Можливості' | t }}</dt><dd class="text-xs">{{ (node()!.capabilities || []).length ? node()!.capabilities.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Перевірені можливості' | t }}</dt><dd class="text-xs">{{ (node()!.tested_capabilities || []).length ? (node()!.tested_capabilities || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Підтримувані workflow' | t }}</dt><dd class="text-xs">{{ (node()!.supported_workflows || []).length ? (node()!.supported_workflows || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Модулі' | t }}</dt><dd class="text-xs">{{ (node()!.modules || []).length ? node()!.modules!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Сервіси' | t }}</dt><dd class="text-xs">{{ (node()!.services || []).length ? node()!.services!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Серійний номер сертифіката' | t }}</dt><dd class="font-mono text-xs">{{ node()!.certificate_serial || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Сертифікат діє до' | t }}</dt><dd>{{ node()!.certificate_expires_at | vertepDate }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Покоління credentials' | t }}</dt><dd>{{ node()!.credential_generation || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Зареєстровано' | t }}</dt><dd>{{ node()!.registered_at | vertepDate }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Відкликано' | t }}</dt><dd>{{ (node()!.revoked_at || 'Ні') | t }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="node-backends">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Движки можливостей' | t }}</h3>
              @for (entry of capabilityBackends(); track entry.capability) {
                <div class="flex justify-between gap-4 py-1 text-sm"><span>{{ entry.capability }}</span><span class="font-medium">{{ entry.backend }}</span></div>
              } @empty { <p class="text-sm text-slate-500">{{ 'Немає даних' | t }}</p> }
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Самодіагностика (self-test)' | t }}</h3>
              @if (selfTestReport(); as report) {
                <div class="space-y-2 text-sm" data-testid="node-self-test-report">
                  <p class="font-semibold">Worker: {{ report.label | t }}</p>
                  @if (report.checkedAt) { <p>{{ 'Остання перевірка' | t }}: {{ report.checkedAt | vertepDate }}</p> }
                  @if (report.reason) { <p>{{ report.reason | t }}</p> }
                  <ul>
                    @for (check of report.checks; track check.name) {
                      <li><span>{{ check.name | t }}</span> · <strong>{{ check.label | t }}</strong>
                        @if (check.reason) { <span> · {{ check.reason | t }}</span> }
                      </li>
                    } @empty { <li>{{ 'Окремі результати перевірок не надійшли' | t }}</li> }
                  </ul>
                </div>
              } @else {
                <p class="text-sm text-slate-500">{{ 'Немає даних про самодіагностику' | t }}</p>
              }
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Дії з вузлом' | t }}</h3>
              <div class="grid grid-cols-2 sm:grid-cols-3 gap-2">
                @for (action of availableActions(); track action.value) {
                  <button (click)="runAction({action: action.value})"
                          [disabled]="actioning()"
                          class="px-3 py-2 text-sm border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50">
                    {{ (action.label) | t }}
                  </button>
                }
              </div>
            </div>
          </div>

          <div class="space-y-5">
            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Статус онлайну' | t }}</h3>
              <div class="flex items-center gap-2 mb-2">
                <span class="w-2.5 h-2.5 rounded-full"
                      [class.bg-emerald-500]="isOnline()"
                      [class.bg-slate-400]="!isOnline()"></span>
                <span class="text-sm font-medium">{{ (statusLabel()) | t }}</span>
              </div>
              @if (heartbeatAge()) {
                <p class="text-xs text-slate-500">{{ 'Останній heartbeat:' | t }} {{ (heartbeatAge()) | t }} {{ 'тому' | t }}</p>
              }
              <button (click)="runAction({action: 'self-test'})"
                      [disabled]="actioning() || isBusy()"
                      data-testid="self-test-button"
                      class="mt-3 w-full px-3 py-2 text-sm bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50">
                    {{ 'Самодіагностика' | t }}
              </button>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Стан оновлення' | t }}</h3>
              <dl class="text-sm space-y-1">
                <div><dt class="text-slate-500">{{ 'Бажаний стан' | t }}</dt><dd>{{ (node()!.update_state.desired_state ? nodeStatus(node()!.update_state.desired_state!) : 'Немає') | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Цільова версія' | t }}</dt><dd>{{ node()!.update_state.update_target_version || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Rollback версія' | t }}</dt><dd>{{ node()!.update_state.rollback_target_version || '—' }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Видалення вузла' | t }}</h3>
              <p class="text-xs text-slate-500 mb-3">{{ 'Відклик сертифіката та видалення з реєстру.' | t }}</p>
              <button (click)="revoke()"
                      class="w-full px-3 py-2 text-sm bg-red-600 text-white rounded-lg hover:bg-red-700">
                    {{ 'Відкликати' | t }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
export class WorkerDetailComponent extends WorkerDetailController {}
