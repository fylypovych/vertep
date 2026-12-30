import { ChangeDetectionStrategy, Component, computed, ElementRef, input, output, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { TPipe } from '../../core/i18n/t.pipe';
import { WorkflowStep } from '../../core/api/resources.api';

type Link = [string, number];
type Prompt = Record<string, { class_type: string; inputs: Record<string, unknown>; _meta?: Record<string, unknown> }>;
type Port = { name: string; type: string; required: boolean };
type GraphNode = { id: string; kind: string; x: number; y: number; height: number; inputs: Port[]; outputs: string[]; missing: string[] };
type GraphEdge = { from: string; slot: number; to: string; input: string; path: string };

const WIDTH = 176;
const LIMIT = 100;
const portY = (index: number) => 58 + index * 18;

const isLink = (value: unknown): value is Link => Array.isArray(value) && value.length === 2
  && (typeof value[0] === 'string' || typeof value[0] === 'number') && Number.isInteger(value[1]);

export function parsePrompt(content: string): Prompt | null {
  if (content.length > 2_000_000) return null;
  try {
    const raw: unknown = JSON.parse(content.trim() || '{}');
    return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as Prompt : null;
  } catch { return null; }
}

function steps(prompt: Prompt) {
  return Object.entries(prompt).filter(([, node]) => !!node && typeof node === 'object' && typeof node.class_type === 'string');
}

/** Required connections that are still empty; a step the catalogue does not know is never judged. */
export function missingLinks(content: string, catalog: WorkflowStep[]): { id: string; kind: string; input: string }[] {
  const prompt = parsePrompt(content);
  const known = new Map(catalog.map(step => [step.name, step]));
  return !prompt ? [] : steps(prompt).flatMap(([id, node]) => (known.get(node.class_type)?.inputs ?? [])
    .filter(item => item.link && item.required && !(item.name in (node.inputs ?? {})))
    .map(item => ({ id, kind: node.class_type, input: item.name })));
}

const accepts = (inputType: string, outputType: string): boolean =>
  inputType === '*' || outputType === '*' || inputType.split(',').includes(outputType);

/** Projection of real ComfyUI API-format references; the template itself stays the only source. */
export function buildWorkflowGraph(content: string, catalog: WorkflowStep[] = []) {
  const prompt = content.trim() ? parsePrompt(content) : null;
  const records = prompt ? steps(prompt) : [];
  if (!records.length) return null;
  const visible = records.slice(0, LIMIT);
  const ids = new Set(visible.map(([id]) => id));
  const known = new Map(catalog.map(step => [step.name, step]));
  const missing = missingLinks(content, catalog);
  const links = visible.flatMap(([id, node]) => Object.entries(node.inputs ?? {})
    .flatMap(([name, value]) => isLink(value) && ids.has(String(value[0])) ? [{ from: String(value[0]), slot: value[1], to: id, input: name }] : []));
  // Kahn's algorithm: dependency depth determines columns; cycles stay in the last column.
  const incoming = new Map(visible.map(([id]) => [id, links.filter(link => link.to === id).length]));
  const depth = new Map(visible.map(([id]) => [id, 0]));
  const queue = visible.map(([id]) => id).filter(id => !incoming.get(id));
  for (let cursor = 0; cursor < queue.length; cursor++) {
    for (const link of links.filter(value => value.from === queue[cursor])) {
      depth.set(link.to, Math.max(depth.get(link.to)!, depth.get(link.from)! + 1));
      incoming.set(link.to, incoming.get(link.to)! - 1);
      if (!incoming.get(link.to)) queue.push(link.to);
    }
  }
  const lastColumn = Math.max(0, ...depth.values()) + 1;
  const bottoms = new Map<number, number>();
  const nodes: GraphNode[] = visible.map(([id, node]) => {
    const step = known.get(node.class_type);
    const inputs: Port[] = (step?.inputs ?? []).filter(item => item.link).map(({ name, type, required }) => ({ name, type, required }));
    // A connected parameter or an unknown step still shows the inputs it really uses.
    for (const link of links) {
      if (link.to === id && !inputs.some(port => port.name === link.input)) inputs.push({ name: link.input, type: '', required: false });
    }
    const used = Math.max(-1, ...links.filter(link => link.from === id).map(link => link.slot));
    const outputs = step?.outputs ?? Array.from({ length: used + 1 }, () => '');
    const height = portY(Math.max(inputs.length, outputs.length, 1)) - 4;
    const saved = node._meta?.['position'];
    const placed = Array.isArray(saved) && saved.length === 2 && saved.every(value => Number.isFinite(value) && value >= 0 && value <= 20000);
    const column = incoming.get(id)! > 0 ? lastColumn : depth.get(id)!;
    const y = bottoms.get(column) ?? 16;
    if (!placed) bottoms.set(column, y + height + 22);
    return { id, kind: node.class_type, x: placed ? saved[0] : 16 + column * 230, y: placed ? saved[1] : y, height, inputs, outputs,
      missing: missing.filter(item => item.id === id).map(item => item.input) };
  });
  return { nodes, edges: drawEdges(nodes, links), total: records.length, ...extent(nodes) };
}

function extent(nodes: GraphNode[]) {
  return { width: Math.max(350, ...nodes.map(node => node.x + WIDTH + 24)), height: Math.max(160, ...nodes.map(node => node.y + node.height + 24)) };
}

function drawEdges(nodes: GraphNode[], links: Omit<GraphEdge, 'path'>[]): GraphEdge[] {
  const byId = new Map(nodes.map(node => [node.id, node]));
  return links.map(link => {
    const a = byId.get(link.from)!, b = byId.get(link.to)!;
    const x1 = a.x + WIDTH, y1 = a.y + portY(link.slot);
    const x2 = b.x, y2 = b.y + portY(b.inputs.findIndex(port => port.name === link.input));
    return { ...link, path: `M ${x1} ${y1} C ${x1 + 40} ${y1}, ${x2 - 40} ${y2}, ${x2} ${y2}` };
  });
}

@Component({
  selector: 'app-workflow-graph',
  standalone: true,
  imports: [FormsModule, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  styles: [`
    :host { display:block; min-width:0; }
    .graph-scroll { overflow:auto; max-width:100%; max-height:420px; }
    .graph-node { fill:hsl(var(--card)); stroke:hsl(var(--border)); stroke-width:1.5; }
    .graph-node.selected { stroke:hsl(var(--primary)); stroke-width:2.5; }
    .graph-node.incomplete { stroke:hsl(var(--destructive)); }
    .graph-step { cursor:grab; touch-action:none; }
    .graph-port { fill:hsl(var(--primary)); stroke:hsl(var(--card)); stroke-width:1.5; cursor:crosshair; touch-action:none; }
    .graph-port.empty { fill:hsl(var(--destructive)); }
    text { user-select:none; pointer-events:none; }
  `],
  template: `
    <div class="mt-2 grid gap-3" [class.md:grid-cols-[13rem_minmax(0,1fr)]]="catalog().length">
      @if (catalog().length) {
        <section class="min-w-0" data-testid="workflow-palette">
          <label class="block text-xs text-muted-foreground">{{ 'Доступні кроки' | t }}
            <input type="search" class="mt-1 w-full rounded-lg border border-border bg-card px-2 py-1 text-sm text-foreground" [placeholder]="'Пошук' | t" [ngModel]="search()" (ngModelChange)="search.set($event)">
          </label>
          <ul class="mt-2 max-h-40 space-y-1 overflow-auto md:max-h-80">
            @for (step of palette(); track step.name) {
              <li><button type="button" draggable="true" class="w-full rounded-md border border-border bg-card px-2 py-1 text-left text-xs hover:border-primary" data-testid="workflow-palette-step"
                    [title]="step.name + ' · ' + step.category" (click)="add(step)" (dragstart)="$event.dataTransfer?.setData('text/plain', step.name)">{{ label()(step.name) | t }}</button></li>
            } @empty { <li class="text-xs text-muted-foreground">{{ 'Нічого не знайдено' | t }}</li> }
          </ul>
        </section>
      }
      <div class="min-w-0">
        @if (graph(); as view) {
          <p class="text-xs text-muted-foreground">{{ 'Вузли' | t }}: {{ view.total }} · {{ 'Зв’язки' | t }}: {{ view.edges.length }}</p>
          <div class="graph-scroll mt-2 rounded-lg border border-border bg-card text-foreground" tabindex="0" [attr.aria-label]="'Схема процесу' | t"
               (dragover)="$event.preventDefault()" (drop)="dropStep($event)">
            <svg #canvas [attr.width]="view.width" [attr.height]="view.height" role="img" [attr.aria-label]="'Схема процесу' | t"
                 (pointermove)="move($event)" (pointerup)="release($event)" (pointercancel)="action.set(null)">
              @for (edge of view.edges; track edge.to + edge.input) {
                <path [attr.d]="edge.path" fill="none" stroke="currentColor" stroke-opacity=".5" stroke-width="1.5" />
              }
              @if (wire(); as line) { <line [attr.x1]="line.x1" [attr.y1]="line.y1" [attr.x2]="line.x2" [attr.y2]="line.y2" stroke="hsl(var(--primary))" stroke-width="2" pointer-events="none" /> }
              @for (node of view.nodes; track node.id) {
                <g [attr.transform]="'translate(' + node.x + ',' + node.y + ')'" class="graph-step" [attr.data-step]="node.id" (pointerdown)="grab($event, node)">
                  <rect [attr.width]="nodeWidth" [attr.height]="node.height" rx="8" class="graph-node" [class.selected]="selected() === node.id" [class.incomplete]="node.missing.length" />
                  <text x="10" y="19" fill="currentColor" font-size="12" font-weight="600">{{ node.id }}</text>
                  <text x="10" y="37" fill="currentColor" font-size="11">{{ short(label()(node.kind) | t, 26) }}</text>
                  @for (port of node.inputs; track port.name) {
                    <circle cx="0" [attr.cy]="portY($index)" r="6" class="graph-port" [class.empty]="node.missing.includes(port.name)" [attr.data-node]="node.id" [attr.data-input]="port.name" />
                    <text x="10" [attr.y]="portY($index) + 3" fill="currentColor" font-size="9">{{ short(port.name, 14) }}</text>
                  }
                  @for (type of node.outputs; track $index) {
                    <circle [attr.cx]="nodeWidth" [attr.cy]="portY($index)" r="6" class="graph-port" [attr.data-node]="node.id" [attr.data-output]="$index" (pointerdown)="pull($event, node, $index)" />
                    <text [attr.x]="nodeWidth - 10" [attr.y]="portY($index) + 3" text-anchor="end" fill="currentColor" font-size="9">{{ short(type, 12) }}</text>
                  }
                  <title>{{ node.id }} · {{ label()(node.kind) | t }}</title>
                </g>
              }
            </svg>
          </div>
          @if (view.total > view.nodes.length) { <p class="text-xs text-muted-foreground">{{ 'Великі схеми показано частково.' | t }}</p> }
          <ul class="sr-only">
            @for (edge of view.edges; track edge.to + edge.input) { <li>{{ edge.from }} → {{ edge.to }} ({{ edge.input }})</li> }
          </ul>
          @if (problem()) { <p role="alert" class="mt-2 text-sm text-destructive">{{ problem() | t }}</p> }
          @if (current(); as node) {
            <fieldset class="mt-3 rounded-lg border border-border bg-card p-3" data-testid="workflow-links">
              <legend class="px-1 text-sm font-semibold">{{ 'Зв’язки кроку' | t }} {{ node.id }}</legend>
              <div class="grid gap-2 sm:grid-cols-2">
                @for (port of node.inputs; track port.name) {
                  @if (port.type) {
                    <label class="block min-w-0 text-xs text-muted-foreground">{{ port.name }}{{ port.required ? ' *' : '' }}
                      <select class="mt-1 w-full rounded border border-border bg-card px-2 py-1 text-sm text-foreground" [attr.data-testid]="'workflow-link-' + port.name"
                              [ngModel]="sourceOf(node.id, port.name)" (ngModelChange)="setSource(node.id, port.name, $event)">
                        <option value="">{{ 'Не з’єднано' | t }}</option>
                        @for (source of sources(node.id, port); track source.value) { <option [value]="source.value">{{ source.id }} · {{ label()(source.kind) | t }} · {{ source.type }}</option> }
                      </select>
                    </label>
                  }
                }
              </div>
              <button type="button" class="mt-3 rounded-lg border border-border px-3 py-1.5 text-sm text-destructive" data-testid="workflow-remove-step" (click)="remove(node.id)">{{ 'Видалити крок' | t }}</button>
            </fieldset>
          }
        } @else {
          <p class="text-sm text-muted-foreground">{{ (catalog().length ? 'Додайте перший крок зі списку.' : 'Немає даних') | t }}</p>
        }
      </div>
    </div>
  `,
})
export class WorkflowGraphComponent {
  readonly content = input.required<string>();
  readonly catalog = input<WorkflowStep[]>([]);
  readonly selected = input<string | null>(null);
  readonly label = input<(kind: string) => string>(kind => kind);
  /** `structure` is false when only a picture position changed. */
  readonly changed = output<{ content: string; structure: boolean }>();
  readonly pick = output<string | null>();

  readonly nodeWidth = WIDTH;
  readonly portY = portY;
  readonly search = signal('');
  readonly problem = signal('');
  private readonly canvas = viewChild<ElementRef<SVGSVGElement>>('canvas');
  /** What the pointer is doing: moving a step or pulling a connection from an output. */
  readonly action = signal<{ kind: 'move' | 'pull'; id: string; slot: number; startX: number; startY: number; x: number; y: number; moved: boolean } | null>(null);

  private readonly saved = computed(() => buildWorkflowGraph(this.content(), this.catalog()));
  readonly graph = computed(() => {
    const view = this.saved(), action = this.action();
    if (!view || action?.kind !== 'move' || !action.moved) return view;
    const nodes = view.nodes.map(node => node.id === action.id ? { ...node, ...this.shifted(node, action) } : node);
    return { ...view, nodes, edges: drawEdges(nodes, view.edges), ...extent(nodes) };
  });
  readonly current = computed(() => this.saved()?.nodes.find(node => node.id === this.selected()) ?? null);
  readonly wire = computed(() => {
    const action = this.action(), node = this.saved()?.nodes.find(item => item.id === action?.id);
    return action?.kind === 'pull' && node ? { x1: node.x + WIDTH, y1: node.y + portY(action.slot), x2: action.x, y2: action.y } : null;
  });
  readonly palette = computed(() => {
    const term = this.search().trim().toLocaleLowerCase();
    return this.catalog().filter(step => !term || [step.name, step.title, step.category, this.label()(step.name)]
      .some(text => text.toLocaleLowerCase().includes(term))).slice(0, 200);
  });

  short = (text: string, length: number): string => text.length > length ? text.slice(0, length - 1) + '…' : text;

  private shifted(node: { x: number; y: number }, action: { startX: number; startY: number; x: number; y: number }) {
    return { x: Math.max(0, Math.round(node.x + action.x - action.startX)), y: Math.max(0, Math.round(node.y + action.y - action.startY)) };
  }

  private point(event: MouseEvent) {
    const box = this.canvas()!.nativeElement.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }

  grab(event: PointerEvent, node: GraphNode): void { this.begin(event, 'move', node.id, 0); }
  pull(event: PointerEvent, node: GraphNode, slot: number): void {
    event.stopPropagation();
    this.begin(event, 'pull', node.id, slot);
  }
  private begin(event: PointerEvent, kind: 'move' | 'pull', id: string, slot: number): void {
    if (event.button !== 0) return;
    const at = this.point(event);
    this.canvas()!.nativeElement.setPointerCapture(event.pointerId);
    this.action.set({ kind, id, slot, startX: at.x, startY: at.y, ...at, moved: false });
  }

  move(event: PointerEvent): void {
    const action = this.action();
    if (!action) return;
    const at = this.point(event);
    this.action.set({ ...action, ...at, moved: action.moved || Math.hypot(at.x - action.startX, at.y - action.startY) > 4 });
  }

  release(event: PointerEvent): void {
    const action = this.action();
    this.action.set(null);
    if (!action) return;
    if (action.kind === 'pull') {
      const port = document.elementFromPoint(event.clientX, event.clientY) as SVGElement | null;
      if (port?.dataset['input'] && port.dataset['node']) this.connect(action.id, action.slot, port.dataset['node'], port.dataset['input']);
      return;
    }
    if (!action.moved) return this.pick.emit(action.id);
    const node = this.saved()?.nodes.find(item => item.id === action.id);
    if (node) this.edit(prompt => this.place(prompt, node.id, this.shifted(node, action)), false);
  }

  /** ComfyUI ignores unknown `_meta` keys, so the picture is kept without changing the format. */
  private place(prompt: Prompt, id: string, at: { x: number; y: number }): void {
    prompt[id]._meta = { ...prompt[id]._meta, position: [at.x, at.y] };
  }

  dropStep(event: DragEvent): void {
    event.preventDefault();
    const step = this.catalog().find(item => item.name === event.dataTransfer?.getData('text/plain'));
    if (step) this.add(step, this.point(event));
  }

  add(step: WorkflowStep, at?: { x: number; y: number }): void {
    let id = '';
    this.edit(prompt => {
      id = String(Math.max(0, ...Object.keys(prompt).map(Number).filter(Number.isInteger)) + 1);
      prompt[id] = { class_type: step.name, inputs: Object.fromEntries(step.inputs.filter(item => !item.link && item.required).map(item => [item.name, item.default])),
        _meta: { title: step.title } };
      if (at) this.place(prompt, id, { x: Math.max(0, Math.round(at.x)), y: Math.max(0, Math.round(at.y)) });
    });
    if (id) this.pick.emit(id);
  }

  remove(id: string): void {
    this.edit(prompt => {
      delete prompt[id];
      for (const [, node] of steps(prompt)) {
        for (const [name, value] of Object.entries(node.inputs ?? {})) if (isLink(value) && String(value[0]) === id) delete node.inputs[name];
      }
    });
    this.pick.emit(null);
  }

  sourceOf(id: string, name: string): string {
    const edge = this.saved()?.edges.find(item => item.to === id && item.input === name);
    return edge ? `${edge.from}:${edge.slot}` : '';
  }

  sources(id: string, port: Port) {
    return (this.saved()?.nodes ?? []).filter(node => node.id !== id).flatMap(node => node.outputs
      .map((type, slot) => ({ value: `${node.id}:${slot}`, id: node.id, kind: node.kind, type }))
      .filter(source => source.type && accepts(port.type, source.type) || source.value === this.sourceOf(id, port.name)));
  }

  setSource(id: string, name: string, value: string): void {
    if (!value) return this.edit(prompt => { delete prompt[id].inputs[name]; });
    const at = value.lastIndexOf(':');
    this.connect(value.slice(0, at), Number(value.slice(at + 1)), id, name);
  }

  private connect(from: string, slot: number, to: string, name: string): void {
    this.problem.set('');
    const view = this.saved()!;
    const output = view.nodes.find(node => node.id === from)?.outputs[slot];
    const port = view.nodes.find(node => node.id === to)?.inputs.find(item => item.name === name);
    if (!output || !port?.type || !accepts(port.type, output)) return this.problem.set('Ці кроки не можна з’єднати: різні типи даних.');
    const upstream = [from], seen = new Set(upstream);
    for (const id of upstream) {
      for (const edge of view.edges) if (edge.to === id && !seen.has(edge.from)) { seen.add(edge.from); upstream.push(edge.from); }
    }
    if (seen.has(to)) return this.problem.set('Такий зв’язок замкнув би схему в коло.');
    this.edit(prompt => { prompt[to].inputs = { ...prompt[to].inputs, [name]: [from, slot] }; });
  }

  private edit(change: (prompt: Prompt) => void, structure = true): void {
    this.problem.set('');
    const prompt = parsePrompt(this.content());
    if (!prompt) return this.problem.set('Невалідний формат JSON');
    change(prompt);
    this.changed.emit({ content: JSON.stringify(prompt, null, 2), structure });
  }
}
