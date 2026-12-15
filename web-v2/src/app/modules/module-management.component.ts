import { Component } from '@angular/core';
import { CommonModule } from '@angular/common';
import { TPipe } from '../core/i18n/t.pipe';
import { ModuleManagementController } from './module-management.controller';

@Component({
  selector: 'app-module-management',
  standalone: true,
  imports: [CommonModule, TPipe],
  template: `
  <div class="panel-page p-6 space-y-4" data-testid="module-management">
    <div class="panel-page-heading">
      <h1 class="text-2xl font-semibold text-slate-900 dark:text-slate-100">{{ 'Модулі' | t }}</h1>
      <p class="text-sm text-slate-500">{{ 'Порядок для кожного модуля: встановити → розмістити на вузлі → погодити права → вузол запускає модуль → активувати. Вузол без потрібних ресурсів показує причину й не приймає модуль.' | t }}</p>
    </div>
    @if (error()) { <div class="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800" role="alert" data-testid="module-error">{{ error() }}</div> }
    @if (core(); as runtime) {
      @if (deploymentText(runtime)) {
        <div class="rounded-lg border border-slate-200 dark:border-slate-700 p-3 text-sm space-y-1" data-testid="core-runtime">
          <p role="status" data-testid="deployment-state">{{ deploymentText(runtime) | t }}</p>
          @if (runtime.deployment?.message) { <p class="text-amber-700">{{ runtime.deployment!.message! | t }}</p> }
          @if (runtime.deployment?.error) { <p class="text-red-700" data-testid="deployment-error">{{ runtime.deployment!.error }}</p> }
        </div>
      }
    }
    <div class="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3 items-start" data-testid="module-grid">
    @for (module of modules(); track module.module_id) {
      <section class="bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 p-4 space-y-3" [attr.data-testid]="'module-' + module.module_id">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-lg font-semibold">{{ module.label | t }}</h2>
          <span class="text-xs text-slate-500">{{ module.module_id }} · {{ module.version }}</span>
          <span class="text-xs rounded px-2 py-0.5 bg-slate-100 dark:bg-slate-700" [attr.data-testid]="'module-state-' + module.module_id">{{ stateText(module.state) | t }}</span>
          @if (module.requires_gpu) {
            <span class="text-xs rounded px-2 py-0.5" [class]="hasGpu() ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-800'"
                  [attr.data-testid]="'module-gpu-' + module.module_id">
              {{ (hasGpu() ? 'GPU виявлено' : 'GPU не виявлено') | t }}
            </span>
          }
          @if (module.target === 'isolated_lab') { <span class="text-xs rounded px-2 py-0.5 bg-sky-100 text-sky-800">{{ 'Лише окрема nonproduction VM' | t }}</span> }
        </div>
        @if (initialSetupPending(module)) {
          <p class="text-sm text-slate-600">{{ (module.initial_setup?.state === 'installed' ? 'Встановлено, очікує вузол' : 'Встановлення після першого запуску триває') | t }}</p>
          @if (module.initial_setup?.error; as error) { <p class="text-sm text-amber-700">{{ error }}</p> }
        } @else if (module.initial_setup?.state === 'failed' && module.state !== 'ACTIVE') {
          <p class="text-sm text-red-700" role="alert">{{ 'Не вдалося активувати модуль під час першого запуску' | t }}: {{ module.initial_setup.error }}</p>
        }
        @if (module.system) {
          <p class="text-sm" [attr.data-testid]="'system-health-' + module.module_id">
            {{ (module.health === 'RUNNING' ? 'Працює' : 'Недоступний') | t }} ·
            <span class="text-slate-500">{{ 'Розгортається й оновлюється разом із релізом Vertep' | t }}</span>
          </p>
        } @else {
        <table class="w-full text-sm">
          <thead><tr class="text-left text-slate-500"><th class="py-1">{{ 'Вузол' | t }}</th><th>{{ 'Розміщення' | t }}</th><th>{{ 'Готовність' | t }}</th></tr></thead>
          <tbody>
          @for (entry of module.nodes; track entry.node_id) {
            <tr class="border-t border-slate-100 dark:border-slate-700 align-top" [attr.data-testid]="'module-node-' + module.module_id + '-' + entry.node_id">
              <td class="py-1.5 pr-2">{{ entry.node_id }}</td>
              <td class="py-1.5 pr-2">
                @if (module.placement.includes(entry.node_id)) {
                  <span class="text-emerald-700" [attr.data-testid]="'placed-' + module.module_id + '-' + entry.node_id">{{ 'Розміщено' | t }}</span>
                  @if (isAdmin()) {
                    <button class="ml-2 text-xs underline text-slate-600 disabled:opacity-50" [disabled]="busy() || module.state === 'ACTIVE'"
                            (click)="place(module, entry.node_id, false)" [attr.data-testid]="'unplace-' + module.module_id + '-' + entry.node_id">{{ 'Прибрати' | t }}</button>
                  }
                } @else if (isAdmin()) {
                  <button class="px-2 py-1 rounded border text-xs disabled:opacity-50"
                          [disabled]="busy() || module.state === 'NOT_INSTALLED' || entry.compatible_reasons.length > 0"
                          (click)="place(module, entry.node_id, true)" [attr.data-testid]="'place-' + module.module_id + '-' + entry.node_id">{{ 'Розмістити тут' | t }}</button>
                }
                @for (reason of entry.compatible_reasons; track reason) {
                  <div class="text-xs text-amber-700" [attr.data-testid]="'incompatible-' + module.module_id + '-' + entry.node_id">{{ reason | t }}</div>
                }
              </td>
              <td class="py-1.5" [attr.data-testid]="'ready-' + module.module_id + '-' + entry.node_id">
                @if (entry.instance; as instance) {
                  {{ (instance.state === 'READY' ? 'Готовий' : 'Не готовий') | t }}
                  @for (reason of instance.reasons; track reason) { <div class="text-xs text-slate-500">{{ reasonText(reason) | t }}</div> }
                  @if (instance.health_error) { <div class="text-xs text-red-700">{{ instance.health_error }}</div> }
                } @else { <span class="text-slate-400">{{ 'Вузол не повідомляв модуль' | t }}</span> }
              </td>
            </tr>
          }
          </tbody>
        </table>
        }
        @if (moduleError()?.module === module.module_id) {
          <div class="rounded-lg border border-red-300 bg-red-50 p-2 text-sm text-red-800" role="alert" [attr.data-testid]="'module-action-error-' + module.module_id">{{ moduleError()!.message }}</div>
        }
        @if (isAdmin() && !module.system) {
          @if (progress(module); as step) {
            <div class="space-y-1" [attr.data-testid]="'progress-' + module.module_id">
              <div class="flex justify-between text-xs">
                <span [class]="step.waiting ? 'text-amber-700' : 'text-slate-500'">{{ step.label | t }}</span>
                <span class="text-slate-500">{{ step.done }}/5 · {{ step.percent }}%</span>
              </div>
              <div class="h-2 rounded-full bg-slate-200 dark:bg-slate-700 overflow-hidden" role="progressbar"
                   aria-valuemin="0" aria-valuemax="100" [attr.aria-valuenow]="step.percent" [attr.aria-label]="module.label | t">
                <div class="h-full rounded-full transition-all" [style.width.%]="step.percent"
                     [ngClass]="step.waiting ? 'bg-amber-500 animate-pulse' : 'bg-emerald-500'"></div>
              </div>
            </div>
          }
          <ol class="space-y-2 text-sm" [attr.data-testid]="'steps-' + module.module_id">
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-slate-500">1.</span><span class="w-32">{{ 'Встановлення' | t }}</span>
              @if (module.state === 'NOT_INSTALLED') {
                @if (module.bundled) {
                  <button class="px-3 py-1.5 rounded-lg bg-emerald-600 text-white disabled:opacity-50" [disabled]="busy()" (click)="run('install', { bundled: module.module_id })" [attr.data-testid]="'install-' + module.module_id">{{ 'Встановити' | t }}</button>
                } @else { <span class="text-slate-500">{{ 'Встановлюється з пакета в «Оновленні»' | t }}</span> }
              } @else { <span class="text-emerald-700">✓ {{ 'Встановлено' | t }}</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-slate-500">2.</span><span class="w-32">{{ 'Вузол' | t }}</span>
              @if (module.placement.length) { <span class="text-emerald-700">✓ {{ module.placement.join(', ') }}</span> }
              @else { <span class="text-slate-500">{{ 'Натисніть «Розмістити тут» біля вузла в таблиці вище' | t }}</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-slate-500">3.</span><span class="w-32">{{ 'Права' | t }}</span>
              @if (!module.permissions.length) { <span class="text-emerald-700">✓ {{ 'Не потрібні' | t }}</span> }
              @else if (approved(module)) { <span class="text-emerald-700">✓ {{ module.permissions.join(', ') }}</span> }
              @else {
                <button class="px-3 py-1.5 rounded-lg border disabled:opacity-50" [disabled]="busy() || module.state === 'NOT_INSTALLED'" (click)="approve(module)" [attr.data-testid]="'approve-' + module.module_id">{{ 'Погодити права' | t }}: {{ module.permissions.join(', ') }}</button>
              }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-slate-500">4.</span><span class="w-32">{{ 'Запуск на вузлі' | t }}</span>
              @if (reported(module)) { <span class="text-emerald-700">✓ {{ 'Вузол повідомив модуль' | t }}</span> }
              @else if (module.placement.length && approved(module)) { <span class="text-slate-500" [attr.data-testid]="'waiting-node-' + module.module_id">{{ 'Очікуємо, поки вузол запустить модуль і повідомить про нього' | t }}</span> }
              @else { <span class="text-slate-400">—</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-slate-500">5.</span><span class="w-32">{{ 'Активація' | t }}</span>
              @if (module.state === 'ACTIVE') {
                <span class="text-emerald-700">✓ {{ 'Активний' | t }}</span>
              } @else {
                <button class="px-3 py-1.5 rounded-lg bg-emerald-600 text-white disabled:opacity-50" [disabled]="busy() || !!activationBlocker(module)" (click)="run('activate', { module_id: module.module_id })" [attr.data-testid]="'activate-' + module.module_id">{{ 'Активувати' | t }}</button>
                @if (activationBlocker(module); as blocker) { <span class="text-xs text-slate-500" [attr.data-testid]="'activate-blocker-' + module.module_id">{{ blocker | t }}</span> }
              }
            </li>
          </ol>
          @if (module.state !== 'NOT_INSTALLED') {
            <div class="flex flex-wrap gap-2 text-sm border-t border-slate-100 dark:border-slate-700 pt-3">
              @if (module.state === 'ACTIVE') {
                <button class="px-3 py-1.5 rounded-lg border disabled:opacity-50" [disabled]="busy()" (click)="run('deactivate', { module_id: module.module_id })" [attr.data-testid]="'deactivate-' + module.module_id">{{ 'Вимкнути' | t }}</button>
              }
              <button class="px-3 py-1.5 rounded-lg border border-red-300 text-red-700 disabled:opacity-50" [disabled]="busy()" (click)="uninstall(module)" [attr.data-testid]="'uninstall-' + module.module_id">{{ 'Видалити (з архівом)' | t }}</button>
            </div>
          }
        }
      </section>
    }
    </div>
  </div>`,
})
export class ModuleManagementComponent extends ModuleManagementController {}
