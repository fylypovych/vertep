import { Component, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { CommonModule } from '@angular/common';
import { ModuleManagementController } from '../../modules/module-management.controller';

@Component({
  selector: 'app-mc-modules',
  standalone: true,
  imports: [CommonModule, TPipe, FormsModule, RouterLink],
  template: `
  <div class="mc-modules-grid space-y-3" data-testid="module-management">
    <div class="flex flex-wrap gap-3 justify-between items-center">
      <p class="text-sm text-muted-foreground">{{ 'Порядок для кожного модуля: встановити → розмістити на вузлі → погодити права → вузол запускає модуль → активувати. Вузол без потрібних ресурсів показує причину й не приймає модуль.' | t }}</p>
      @if (isAdmin()) {
        <a routerLink="/mc/settings" [queryParams]="{tab:'update'}" class="rounded-lg border border-border bg-card px-3 py-2 text-sm font-medium">{{ 'Перевірити оновлення' | t }}</a>
      }
    </div>
    @if (error()) { <div class="rounded-lg border border-destructive mc-health-error-surface p-3 text-sm text-destructive" role="alert" data-testid="module-error">{{ error() }}</div> }
    @if (core(); as runtime) {
      @if (deploymentText(runtime)) {
        <div class="rounded-lg border border-border  p-3 text-sm space-y-1" data-testid="core-runtime">
          <p role="status" data-testid="deployment-state">{{ deploymentText(runtime) | t }}</p>
          @if (runtime.deployment?.message) { <p class="text-warning">{{ runtime.deployment!.message! | t }}</p> }
          @if (runtime.deployment?.error) { <p class="text-destructive" data-testid="deployment-error">{{ runtime.deployment!.error }}</p> }
        </div>
      }
    }
    @if (modules().length) {
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="module-summary">
        @for (stat of summary(); track stat.label) {
          <section class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground">{{ stat.label | t }}</p>
            <p class="mt-1 text-2xl font-bold">{{ stat.count }}</p>
          </section>
        }
      </div>
    }
    <div class="bg-card border border-border rounded-xl p-3 flex flex-wrap items-center gap-2">
      <label class="sr-only" for="module-search">{{ 'Пошук' | t }}</label>
      <input id="module-search" type="search" [ngModel]="search()" (ngModelChange)="search.set($event)" [placeholder]="'Пошук' | t" class="px-3 py-2 w-full max-w-sm min-w-0 bg-background border border-border rounded-lg text-sm">
      @for (item of filters; track item.value) {
        <button type="button" class="rounded-lg border border-border px-3 py-1.5 text-sm" [class.bg-primary]="filter() === item.value" [class.text-primary-foreground]="filter() === item.value" [attr.aria-pressed]="filter() === item.value" (click)="filter.set(item.value)">{{ item.label | t }}</button>
      }
    </div>
    <div class="grid gap-3 lg:grid-cols-2 2xl:grid-cols-3 items-start" data-testid="module-grid">
    @for (module of visibleModules(); track module.module_id) {
      <section class="bg-card  rounded-xl border border-border  p-4 space-y-3" [attr.data-testid]="'module-' + module.module_id">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-lg font-semibold">{{ module.label | t }}</h2>
          <span class="text-xs text-muted-foreground">{{ module.module_id }} · {{ module.version }}</span>
          <span class="text-xs rounded px-2 py-0.5 bg-secondary " [attr.data-testid]="'module-state-' + module.module_id">{{ stateText(module.state) | t }}</span>
          @if (module.requires_gpu) {
            <span class="text-xs rounded px-2 py-0.5" [class]="hasGpu() ? 'mc-health-ok-surface text-success' : 'mc-health-error-surface text-destructive'"
                  [attr.data-testid]="'module-gpu-' + module.module_id">
              {{ (hasGpu() ? 'GPU виявлено' : 'GPU не виявлено') | t }}
            </span>
          }
          @if (module.target === 'isolated_lab') { <span class="text-xs rounded px-2 py-0.5 bg-secondary text-foreground">{{ 'Лише окрема nonproduction VM' | t }}</span> }
        </div>
        @if (initialSetupPending(module)) {
          <p class="text-sm text-muted-foreground">{{ (module.initial_setup?.state === 'installed' ? 'Встановлено, очікує вузол' : 'Встановлення після першого запуску триває') | t }}</p>
          @if (module.initial_setup?.error; as error) { <p class="text-sm text-warning">{{ error }}</p> }
        } @else if (module.initial_setup?.state === 'failed' && module.state !== 'ACTIVE') {
          <p class="text-sm text-destructive" role="alert">{{ 'Не вдалося активувати модуль під час першого запуску' | t }}: {{ module.initial_setup.error }}</p>
        }
        @if (module.system) {
          <p class="text-sm" [attr.data-testid]="'system-health-' + module.module_id">
            {{ (module.health === 'RUNNING' ? 'Працює' : 'Недоступний') | t }} ·
            <span class="text-muted-foreground">{{ 'Розгортається й оновлюється разом із релізом Vertep' | t }}</span>
          </p>
        } @else {
        <div class="overflow-x-auto"><table class="w-full text-sm">
          <thead><tr class="text-left text-muted-foreground"><th class="py-1">{{ 'Вузол' | t }}</th><th>{{ 'Розміщення' | t }}</th><th>{{ 'Готовність' | t }}</th></tr></thead>
          <tbody>
          @for (entry of module.nodes; track entry.node_id) {
            <tr class="border-t border-border  align-top" [attr.data-testid]="'module-node-' + module.module_id + '-' + entry.node_id">
              <td class="py-1.5 pr-2">{{ entry.node_id }}</td>
              <td class="py-1.5 pr-2">
                @if (module.placement.includes(entry.node_id)) {
                  <span class="text-success" [attr.data-testid]="'placed-' + module.module_id + '-' + entry.node_id">{{ 'Розміщено' | t }}</span>
                  @if (isAdmin()) {
                    <button class="ml-2 text-xs underline text-muted-foreground disabled:opacity-50" [disabled]="busy() || module.state === 'ACTIVE'"
                            (click)="place(module, entry.node_id, false)" [attr.data-testid]="'unplace-' + module.module_id + '-' + entry.node_id">{{ 'Прибрати' | t }}</button>
                  }
                } @else if (isAdmin()) {
                  <button class="px-2 py-1 rounded border text-xs disabled:opacity-50"
                          [disabled]="busy() || module.state === 'NOT_INSTALLED' || entry.compatible_reasons.length > 0"
                          (click)="place(module, entry.node_id, true)" [attr.data-testid]="'place-' + module.module_id + '-' + entry.node_id">{{ 'Розмістити тут' | t }}</button>
                }
                @for (reason of entry.compatible_reasons; track reason) {
                  <div class="text-xs text-warning" [attr.data-testid]="'incompatible-' + module.module_id + '-' + entry.node_id">{{ reason | t }}</div>
                }
              </td>
              <td class="py-1.5" [attr.data-testid]="'ready-' + module.module_id + '-' + entry.node_id">
                @if (entry.instance; as instance) {
                  {{ (instance.state === 'READY' ? 'Готовий' : 'Не готовий') | t }}
                  @for (reason of instance.reasons; track reason) { <div class="text-xs text-muted-foreground">{{ reasonText(reason) | t }}</div> }
                  @if (instance.health_error) { <div class="text-xs text-destructive">{{ instance.health_error }}</div> }
                } @else { <span class="text-muted-foreground">{{ 'Вузол не повідомляв модуль' | t }}</span> }
              </td>
            </tr>
          }
          </tbody>
        </table></div>
        }
        @if (moduleError()?.module === module.module_id) {
          <div class="rounded-lg border border-destructive mc-health-error-surface p-2 text-sm text-destructive" role="alert" [attr.data-testid]="'module-action-error-' + module.module_id">{{ moduleError()!.message }}</div>
        }
        @if (isAdmin() && !module.system) {
          @if (progress(module); as step) {
            <div class="space-y-1" [attr.data-testid]="'progress-' + module.module_id">
              <div class="flex justify-between text-xs">
                <span [class]="step.waiting ? 'text-warning' : 'text-muted-foreground'">{{ step.label | t }}</span>
                <span class="text-muted-foreground">{{ step.done }}/5 · {{ step.percent }}%</span>
              </div>
              <div class="h-2 rounded-full bg-secondary  overflow-hidden" role="progressbar"
                   aria-valuemin="0" aria-valuemax="100" [attr.aria-valuenow]="step.percent" [attr.aria-label]="module.label | t">
                <div class="h-full rounded-full transition-all" [style.width.%]="step.percent"
                     [ngClass]="step.waiting ? 'mc-health-fill-warning animate-pulse' : 'mc-health-fill-success'"></div>
              </div>
            </div>
          }
          <ol class="space-y-2 text-sm" [attr.data-testid]="'steps-' + module.module_id">
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-muted-foreground">1.</span><span class="w-32">{{ 'Встановлення' | t }}</span>
              @if (module.state === 'NOT_INSTALLED') {
                @if (module.bundled) {
                  <button class="px-3 py-1.5 rounded-lg bg-primary text-primary-foreground disabled:opacity-50" [disabled]="busy()" (click)="run('install', { bundled: module.module_id })" [attr.data-testid]="'install-' + module.module_id">{{ 'Встановити' | t }}</button>
                } @else { <span class="text-muted-foreground">{{ 'Встановлюється з пакета в «Оновленні»' | t }}</span> }
              } @else { <span class="text-success">✓ {{ 'Встановлено' | t }}</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-muted-foreground">2.</span><span class="w-32">{{ 'Вузол' | t }}</span>
              @if (module.placement.length) { <span class="text-success">✓ {{ module.placement.join(', ') }}</span> }
              @else { <span class="text-muted-foreground">{{ 'Натисніть «Розмістити тут» біля вузла в таблиці вище' | t }}</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-muted-foreground">3.</span><span class="w-32">{{ 'Права' | t }}</span>
              @if (!module.permissions.length) { <span class="text-success">✓ {{ 'Не потрібні' | t }}</span> }
              @else if (approved(module)) { <span class="text-success">✓ {{ module.permissions.join(', ') }}</span> }
              @else {
                <button class="px-3 py-1.5 rounded-lg border disabled:opacity-50" [disabled]="busy() || module.state === 'NOT_INSTALLED'" (click)="approve(module)" [attr.data-testid]="'approve-' + module.module_id">{{ 'Погодити права' | t }}: {{ module.permissions.join(', ') }}</button>
              }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-muted-foreground">4.</span><span class="w-32">{{ 'Запуск на вузлі' | t }}</span>
              @if (reported(module)) { <span class="text-success">✓ {{ 'Вузол повідомив модуль' | t }}</span> }
              @else if (module.placement.length && approved(module)) { <span class="text-muted-foreground" [attr.data-testid]="'waiting-node-' + module.module_id">{{ 'Очікуємо, поки вузол запустить модуль і повідомить про нього' | t }}</span> }
              @else { <span class="text-muted-foreground">—</span> }
            </li>
            <li class="flex flex-wrap items-center gap-2">
              <span class="w-5 text-muted-foreground">5.</span><span class="w-32">{{ 'Активація' | t }}</span>
              @if (module.state === 'ACTIVE') {
                <span class="text-success">✓ {{ 'Активний' | t }}</span>
              } @else {
                <button class="px-3 py-1.5 rounded-lg bg-primary text-primary-foreground disabled:opacity-50" [disabled]="busy() || !!activationBlocker(module)" (click)="run('activate', { module_id: module.module_id })" [attr.data-testid]="'activate-' + module.module_id">{{ 'Активувати' | t }}</button>
                @if (activationBlocker(module); as blocker) { <span class="text-xs text-muted-foreground" [attr.data-testid]="'activate-blocker-' + module.module_id">{{ blocker | t }}</span> }
              }
            </li>
          </ol>
          @if (module.state !== 'NOT_INSTALLED') {
            <div class="flex flex-wrap gap-2 text-sm border-t border-border  pt-3">
              @if (module.state === 'ACTIVE') {
                <button class="px-3 py-1.5 rounded-lg border disabled:opacity-50" [disabled]="busy()" (click)="run('deactivate', { module_id: module.module_id })" [attr.data-testid]="'deactivate-' + module.module_id">{{ 'Вимкнути' | t }}</button>
              }
              <button class="px-3 py-1.5 rounded-lg border border-destructive text-destructive disabled:opacity-50" [disabled]="busy()" (click)="uninstall(module)" [attr.data-testid]="'uninstall-' + module.module_id">{{ 'Видалити (з архівом)' | t }}</button>
            </div>
          }
        }
      </section>
    }
    </div>
  </div>`,
})
export class McModulesComponent extends ModuleManagementController {
  readonly search = signal('');
  readonly filter = signal<string>('all');
  readonly filters = [
    {value:'all',label:'Усі'}, {value:'installed',label:'Встановлені'}, {value:'available',label:'Доступні'},
  ];
  visibleModules() {
    const term = this.search().trim().toLocaleLowerCase();
    return this.modules().filter(m => (this.filter() === 'all' || (this.filter() === 'installed' ? m.state !== 'NOT_INSTALLED' : m.state === 'NOT_INSTALLED')) &&
      (!term || m.module_id.toLocaleLowerCase().includes(term) || m.label.toLocaleLowerCase().includes(term)));
  }
  summary() {
    const modules = this.modules();
    return [
      {label:'Встановлено',count:modules.filter(m => m.state !== 'NOT_INSTALLED').length},
      {label:'Активний',count:modules.filter(m => m.state === 'ACTIVE').length},
      {label:'Доступні',count:modules.filter(m => m.state === 'NOT_INSTALLED').length},
    ];
  }
}
