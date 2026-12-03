import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { UiVersionService } from './services/ui-version.service';

/** Opens the v2 routes in the v3 panel unless the user chose v2 with the panel switch. */
export const uiVersionGuard: CanActivateFn = (_route, state) => {
  const ui = inject(UiVersionService);
  if (ui.version() !== 'v3') return true;
  const target = ui.toV3Route(state.url);
  return inject(Router).createUrlTree([target.path], { queryParams: target.queryParams, fragment: target.fragment });
};
