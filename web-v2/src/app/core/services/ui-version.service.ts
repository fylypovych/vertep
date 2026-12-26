import { Injectable, signal } from '@angular/core';
import { DefaultUrlSerializer, Params, PRIMARY_OUTLET } from '@angular/router';
import { legacyRouteTarget } from '../legacy-route-redirect';

export type UiVersion = 'v2' | 'v3' | 'mc';

export interface MappedRoute {
  path: string;
  queryParams?: Params;
  fragment?: string;
}

/** Compatibility facade for source shared during legacy retirement.
 * The single route registry lives in legacyRouteTarget; no visual setting
 * selects a legacy implementation or mutates routing. */
@Injectable({ providedIn: 'root' })
export class UiVersionService {
  readonly version = signal<UiVersion>('mc').asReadonly();

  setVersion(_version: UiVersion): void {
    // Retired interfaces cannot become active. ThemeService owns appearance.
  }

  toMcRoute(rawUrl: string): MappedRoute {
    const serializer = new DefaultUrlSerializer();
    const source = serializer.parse(rawUrl);
    const target = legacyRouteTarget(
      source.root.children[PRIMARY_OUTLET]?.segments ?? [],
      source.queryParams,
      source.fragment,
    );
    return {
      path: serializer.serialize(target).split(/[?#]/, 1)[0],
      queryParams: Object.keys(target.queryParams).length ? target.queryParams : undefined,
      fragment: target.fragment ?? undefined,
    };
  }

  /** Deprecated: even callers retained in inactive legacy source resolve MC. */
  toV3Route(rawUrl: string): MappedRoute { return this.toMcRoute(rawUrl); }
  toV2Route(rawUrl: string): MappedRoute { return this.toMcRoute(rawUrl); }
}

/** Route prefix for shared pages mounted in more than one historical panel. */
export function panelRoutePrefix(url: string): string {
  return /^\/(?:v3|mc)(?=\/|[?#]|$)/.exec(url)?.[0] ?? '';
}

/** Shared page IDs remain stable in the canonical panel. */
export function panelTestId(url: string, id: string): string {
  return panelRoutePrefix(url) === '/v3' ? `v3-${id}` : id;
}
