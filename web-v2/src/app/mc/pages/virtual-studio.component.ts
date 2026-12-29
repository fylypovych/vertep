import { NgTemplateOutlet } from '@angular/common';
import { STUDIO_THEMES } from './virtual-studio-theme';
import { HttpClient } from '@angular/common/http';
import { Component, computed, DestroyRef, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { catchError, exhaustMap, forkJoin, of, timeout, timer } from 'rxjs';
import { ResourcesApiService } from '../../core/api/resources.api';
import { TPipe } from '../../core/i18n/t.pipe';
import { statusLabel } from '../../core/presentation';

type Task = { task_id: string; stage: string | null; status: string; scene_id?: string | number;
  attempt?: number; version?: number; worker?: string | { node_name: string } | null };
type Job = { job_id: string; topic: string; status: string; lane: string; character_ids: string[];
  progress?: { ready_scenes?: number; total_scenes?: number };
  tasks: Task[]; channels: { channel: string; status: string; version?: number | null }[] };
type Snapshot = { observed_at: string; jobs: Job[]; incomplete?: boolean };
type Actor = { id: string; name: string; still?: string; moving?: string };
const TERMINAL = new Set(['terminal', 'failed']);

@Component({
  selector: 'app-virtual-studio',
  imports: [NgTemplateOutlet, TPipe],
  templateUrl: './virtual-studio.component.html',
  styleUrl: './virtual-studio.component.css',
})
export class VirtualStudioComponent {
  private readonly http = inject(HttpClient);
  private readonly resources = inject(ResourcesApiService);
  private readonly destroyRef = inject(DestroyRef);
  protected readonly snapshot = signal<Snapshot | null>(null);
  protected readonly characters = signal<Actor[]>([]);
  protected readonly selected = signal('');
  protected readonly selectedRole = signal('');
  protected readonly themes = STUDIO_THEMES;
  protected readonly theme = signal(STUDIO_THEMES[0]);
  protected readonly now = signal(Date.now());
  protected readonly badSprites = signal(new Set<string>());
  protected readonly statusText = statusLabel;

  protected readonly fresh = computed(() => {
    const data = this.snapshot();
    const age = data ? this.now() - Date.parse(data.observed_at) : Infinity;
    return !!data && !data.incomplete && age >= -10_000 && age < 25_000;
  });
  protected readonly selectedActor = computed(() => this.characters().find(actor => actor.id === this.selected()));
  protected readonly selectedJobs = computed(() =>
    this.fresh() && this.selectedActor() ? this.jobsFor(this.selected()) : [],
  );

  protected readonly liveRoles = computed(() => {
    if (!this.fresh()) return [];
    return this.theme().roles.flatMap(role => {
      const tasks = (this.snapshot()?.jobs ?? []).flatMap(job => job.tasks
        .filter(task => task.status === 'RUNNING' && task.worker &&
          role.stages.includes(task.stage?.toLowerCase() ?? ''))
        .map(task => ({ ...task, job_id: job.job_id, topic: job.topic })));
      return tasks.length ? [{ ...role, tasks }] : [];
    });
  });
  protected readonly roleDetails = computed(() => this.liveRoles().find(role => role.id === this.selectedRole()));

  constructor() {
    timer(0, 1000).pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => this.now.set(Date.now()));
    timer(0, 8000).pipe(
      exhaustMap(() => forkJoin({
        data: this.http.get<Snapshot>('/api/production/virtual-studio').pipe(timeout(7000), catchError(() => of(null))),
        catalog: this.resources.characterCatalog().pipe(timeout(7000), catchError(() => of(null))),
      })),
      takeUntilDestroyed(this.destroyRef),
    ).subscribe(({data, catalog}) => {
      // Draw only from current authorized results. A failed refresh must not
      // retain prior brand data in the inspector.
      this.snapshot.set(catalog ? data : null);
      this.characters.set(catalog?.items.flatMap(c => {
        if (!c.id) return [];
        const id = c.id;
        const sprites = 'sprites' in c ? c.sprites : undefined;
        const url = (name?: string) => name && this.resources.moduleCharacterReferenceUrl(id, name);
        return [{ id, name: c.name, still: url(sprites?.static), moving: url(sprites?.dynamic) }];
      }) ?? []);
    });
  }

  protected changeTheme(event: Event): void {
    const id = (event.target as HTMLSelectElement).value;
    const theme = this.themes.find(item => item.id === id);
    if (theme) this.theme.set(theme);
  }

  protected selectActor(id: string): void {
    this.selectedRole.set('');
    this.selected.set(id);
  }

  protected selectRole(id: string): void {
    this.selected.set('');
    this.selectedRole.set(id);
  }

  protected actorX(index: number, total: number): number {
    return this.theme().actorArea.x + (index + 0.5) * this.theme().actorArea.width / total;
  }

  private jobsFor(id: string): Job[] {
    return this.snapshot()?.jobs.filter(job => job.character_ids.includes(id)) ?? [];
  }

  protected stateFor(id: string): string {
    if (!this.fresh()) return 'Стан невідомий';
    const jobs = this.jobsFor(id).filter(job => !TERMINAL.has(job.lane));
    if (!jobs.length) return 'Відпочинок';
    if (jobs.some(job => job.lane === 'unknown' || (job.lane === 'active' &&
      !job.tasks.some(task => task.worker || task.status === 'QUEUED')))) return 'Стан невідомий';
    return 'Є незавершена робота';
  }

  /** Animated while the character has work; reduced motion prefers the still image. */
  protected spriteFor(actor: Actor): string | undefined {
    const working = this.stateFor(actor.id) === 'Є незавершена робота' && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    const [first, second] = working ? [actor.moving, actor.still] : [actor.still, actor.moving];
    return first && !this.badSprites().has(first) ? first : second && !this.badSprites().has(second) ? second : undefined;
  }

  protected markBadSprite(url: string): void {
    this.badSprites.update(failed => new Set([...failed, url]));
  }

  protected workerName(worker: Task['worker']): string | undefined {
    return typeof worker === 'string' ? worker : worker?.node_name;
  }
}
