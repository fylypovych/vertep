import { Params, PRIMARY_OUTLET, RedirectFunction, UrlSegment, UrlSegmentGroup, UrlTree } from '@angular/router';
import { mcSettingsPage } from '../mc/mc-settings-tabs';

/**
 * Single compatibility map from V2, V3 and earlier MC URLs to the actual MC pages.
 * Preserve Angular's decoded segments (including encoded IDs and matrix parameters),
 * the complete query parameter object (including repeated values) and the fragment.
 *
 * The mapped route is recognized again by Angular, so AuthGuard, AdminGuard,
 * modulePageGuard and UnsavedGuard all belong to the canonical destination.
 * Unknown paths resolve to the common dashboard, never another legacy shell.
 */
export const legacyRouteRedirect: RedirectFunction = ({ url, queryParams, fragment }) =>
  legacyRouteTarget(url, queryParams, fragment);

export function legacyRouteTarget(
  url: UrlSegment[],
  queryParams: Params,
  fragment: string | null,
): UrlTree {
  const panel = url[0]?.path === 'v3' || url[0]?.path === 'mc' ? url[0].path : '';
  const parts = panel ? url.slice(1) : url;
  const query = { ...queryParams };
  const oldSection = parts[0]?.path ?? '';
  const tab = firstParam(query['tab']);
  const section = firstParam(query['section']);
  let target: UrlSegment[] = [];

  const page = (path: string): void => {
    target = path.split('/').filter(Boolean).map((part, index) =>
      new UrlSegment(part, index === 0 ? parts[0]?.parameters ?? {} : {}));
  };
  const settings = (id: string): void => {
    page('settings');
    query['tab'] = id;
  };

  if (parts.length === 2 && ['jobs', 'workers', 'characters', 'modules'].includes(oldSection)) {
    target = parts;
  } else if (parts.length === 1) {
    switch (oldSection) {
      case 'jobs':
        page(tab === 'queue' ? 'queue' : 'jobs');
        break;
      case 'monitor':
      case 'health':
      case 'alerts':
      case 'logs':
        // V3 treated all of these paths as one monitor workspace with the
        // path supplying a default tab. V2 /alerts was a historical logs alias.
        if (oldSection === 'monitor' || panel === 'v3') {
          const selected = ['alerts', 'logs', 'health', 'integrations'].includes(tab)
            ? tab : oldSection === 'monitor' ? 'health' : oldSection;
          if (selected === 'integrations') settings('connection-status');
          else page(selected);
        } else {
          page(oldSection === 'alerts' && panel === '' ? 'logs' : oldSection);
        }
        break;
      case 'queue':
        page(panel === 'v3' && tab === 'list' ? 'jobs' : 'queue');
        break;
      case 'pipeline':
        if (['models', 'video-engine', 'workflow-mode'].includes(tab)) settings(tab);
        else page('workflows');
        break;
      case 'modules':
        if (tab === 'update' || tab === 'backup') settings(tab);
        else page('modules');
        break;
      case 'settings':
        if (tab === 'system' || (!tab && panel === '')) {
          settings('system-info');
        } else if (panel === 'v3' && ['', 'general'].includes(tab)) {
          settings('overview');
        } else if (tab === 'integrations' && (section === 'secrets' || section === 'telegram')) {
          settings(section);
        } else if (tab === 'integrations' && panel === '') {
          settings('connection-status');
        } else {
          settings(mcSettingsPage(tab, fragment));
        }
        break;
      case 'storyboard':
        page('modules/storyboard');
        break;
      case 'operations':
        page('logs');
        break;
      case 'workflows':
      case 'files': case 'virtual-studio': case 'production-board':
      case 'published': case 'workers': case 'characters': case 'brands':
      case 'lab': case 'profile':
        target = parts;
        break;
    }
  }

  return new UrlTree(
    new UrlSegmentGroup([], {
      [PRIMARY_OUTLET]: new UrlSegmentGroup([new UrlSegment('mc', {}), ...target], {}),
    }),
    query,
    fragment,
  );
}

// Angular stores repeated query values as arrays; use the first value for tab
// selection just like ActivatedRoute.queryParamMap.get without dropping other keys.
function firstParam(value: unknown): string {
  return typeof value === 'string' ? value : Array.isArray(value) && typeof value[0] === 'string' ? value[0] : '';
}
