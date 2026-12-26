import { isConnectionFailure } from './auth.guard';
import { Injectable } from '@angular/core';
import { CanActivate, PRIMARY_OUTLET, Router, UrlTree } from '@angular/router';
import { Observable, of } from 'rxjs';
import { catchError, map, tap } from 'rxjs/operators';
import { AuthApiService } from './api/auth.api';
import { PolicyService } from './services/policy.service';

@Injectable({ providedIn: 'root' })
export class AdminGuard implements CanActivate {
  constructor(private auth: AuthApiService, private router: Router, private policy: PolicyService) {}

  canActivate(): Observable<boolean | UrlTree> {
    return this.auth.getUserProfile().pipe(
      // Issue #75 S1: роль береться лише з валідованої identity; некоректна
      // сесія не потрапляє в адмінські маршрути, а веде на login.
      tap((profile) => { this.policy.userRole.set(profile.role); this.policy.userName.set(profile.display_name || profile.user); this.policy.userBrands.set((profile as { brands?: string[] | null }).brands ?? []); }),
      map((profile) => profile.role === 'admin' ? true : this.legacyPublicFallback()),
      catchError((error) => {
        if (isConnectionFailure(error)) return of(this.router.createUrlTree(['/mc']));
        this.policy.userName.set(null);
        this.policy.userRole.set('moderator');
        this.policy.userBrands.set([]);
        return of(this.router.createUrlTree(['/login']));
      })
    );
  }

  private legacyPublicFallback(): false | UrlTree {
    // V3's pipeline and monitor workspaces showed a public fallback when the
    // requested tab was admin-only. Preserve that behavior through the alias;
    // a direct canonical admin route is still denied, never made public.
    const original = this.router.currentNavigation()?.initialUrl;
    const segments = original?.root.children[PRIMARY_OUTLET]?.segments;
    if (segments?.[0]?.path !== 'v3') return false;
    const workspace = segments[1]?.path;
    const fallback = workspace === 'pipeline' ? { route: '/mc/workflows', tab: 'workflows' }
      : workspace && ['monitor', 'health', 'logs', 'alerts'].includes(workspace)
        ? { route: '/mc/health', tab: 'health' }
        : undefined;
    return fallback ? this.router.createUrlTree([fallback.route], {
      queryParams: { ...original?.queryParams, tab: fallback.tab },
      fragment: original?.fragment ?? undefined,
    }) : false;
  }
}
