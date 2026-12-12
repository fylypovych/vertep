import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { UiVersionService } from './services/ui-version.service';

/** Opens the v2 routes in the chosen panel; MC (Void theme) is the default until the user picks v2 or v3. */
export const uiVersionGuard: CanActivateFn = (_route, state) => {
  const ui = inject(UiVersionService);
  if (ui.version() === 'v2') return true;
  const target = ui.version() === 'mc' ? ui.toMcRoute(state.url) : ui.toV3Route(state.url);
  return inject(Router).createUrlTree([target.path], { queryParams: target.queryParams, fragment: target.fragment });
};
