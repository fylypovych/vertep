import { Injectable } from '@angular/core';
import { ThemeService } from '../services/theme.service';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Observable, catchError, map, throwError } from 'rxjs';
import { basicCredentials, requireSessionIdentity, resolvePasswordPolicy, resolveSessionIdentity } from '../session-identity';
import type {
  ChangePasswordRequest,
  ChangePasswordResponse,
  SessionEnvelope,
  SetupAction,
  UpdateProfileRequest,
  UserProfile,
} from '../models';

export interface SetupStatus {
  configured: boolean;
  wizard_completed?: boolean;
  admin_user_exists?: boolean;
  version?: string;
  installation: string | null;
  hardware: Record<string, unknown>;
  backends: string[];
  setup_action: SetupAction | null;
}

export interface SetupHealth {
  ready: boolean;
  checks: Record<string, string>;
}

export interface SetupCompleteResult {
  installation_id: string;
  core_url?: string;
  core_certificate?: string;
  registration_token?: string;
}

@Injectable({ providedIn: 'root' })
export class AuthApiService {
  private baseUrl = '/api';

  private identityEpoch = 0;

  constructor(private http: HttpClient, private appearance: ThemeService) {}

  private syncAppearance(session: unknown, epoch: number): void {
    if (epoch !== this.identityEpoch) return;
    this.appearance.setAccount(resolveSessionIdentity(session)?.login ?? null);
  }

  private getHeaders(): Record<string, string> {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    const csrf = document.cookie
      .split('; ')
      .find(x => x.startsWith('vertep_csrf='))
      ?.split('=')[1];
    if (csrf) {
      headers['X-CSRF-Token'] = csrf;
    }
    return headers;
  }

  private handleError(err: unknown) {
    // Issue #75 S3: the UI shows the server's own reason, not a generic HTTP line.
    if (err instanceof HttpErrorResponse) {
      const detail = (err.error as { detail?: unknown } | null)?.detail;
      const message = typeof detail === 'string' && detail.trim() ? detail : undefined;
      // #675: CORE's explicit response header survives the HTTPS proxy. A generic
      // 503 is not a first-run signal, and the setup code is never part of it.
      return throwError(() => Object.assign(new Error(message ?? err.message), {
        status: err.status,
        setupRequired: err.status === 503 && err.headers.get('X-Vertep-Setup') === 'required',
      }));
    }
    return throwError(() => err);
  }

  private basicAuth(login: string, password: string): string {
    return basicCredentials(login, password);
  }

  getSession(): Observable<{ authenticated: boolean; user?: string; role?: string }> {
    const epoch = this.identityEpoch;
    return this.http.get<SessionEnvelope>(`${this.baseUrl}/session`, { headers: this.getHeaders() }).pipe(
      // Issue #75 S1: only a complete, server-validated identity counts as signed in.
      map((session) => {
        this.syncAppearance(session, epoch);
        const identity = resolveSessionIdentity(session);
        return identity
          ? { authenticated: true, user: identity.user, role: identity.role }
          : { authenticated: false };
      }),
      catchError(err => {
        if (err?.status === 401) this.syncAppearance(null, epoch);
        return this.handleError(err);
      }),
    );
  }

  createSession(payload: { login: string; password: string; remember?: boolean }): Observable<{ authenticated: boolean }> {
    const epoch = ++this.identityEpoch;
    return this.http.post<SessionEnvelope>(`${this.baseUrl}/session`, { remember: !!payload.remember }, {
      headers: { ...this.getHeaders(), Authorization: `Basic ${this.basicAuth(payload.login, payload.password)}` },
    }).pipe(
      map((session) => {
        this.syncAppearance(session, epoch);
        return { authenticated: resolveSessionIdentity(session) !== null };
      }),
      catchError(err => {
        if (err?.status === 401) this.syncAppearance(null, epoch);
        return this.handleError(err);
      }),
    );
  }

  deleteSession(): Observable<{ authenticated: boolean }> {
    const epoch = ++this.identityEpoch;
    return this.http.delete<{ authenticated: boolean }>(`${this.baseUrl}/session`, { headers: this.getHeaders() }).pipe(
      map(session => { this.syncAppearance(session, epoch); return session; }),
      catchError(this.handleError),
    );
  }

  getUserProfile(): Observable<UserProfile> {
    const epoch = this.identityEpoch;
    return this.http.get<SessionEnvelope>(`${this.baseUrl}/session`, { headers: this.getHeaders() }).pipe(
      // Throws for a missing/unknown role so guards, header and profile agree.
      map((session) => {
        this.syncAppearance(session, epoch);
        const identity = requireSessionIdentity(session);
        return {
          ...identity,
          password_policy: resolvePasswordPolicy(session.password_policy),
        };
      }),
      catchError(err => {
        if (err?.status === 401) this.syncAppearance(null, epoch);
        return this.handleError(err);
      }),
    );
  }

  updateProfile(payload: UpdateProfileRequest): Observable<UserProfile> {
    return this.http.put<SessionEnvelope>(`${this.baseUrl}/session/profile`, payload, { headers: this.getHeaders() }).pipe(
      map((session) => ({
        ...requireSessionIdentity({ authenticated: true, ...session }),
        password_policy: resolvePasswordPolicy(session.password_policy),
      })),
      catchError(this.handleError),
    );
  }

  profileAvatarUrl(revision: number): string {
    return `${this.baseUrl}/session/profile/avatar?v=${revision}`;
  }

  updateProfileAvatar(file: File): Observable<void> {
    return this.http.put<void>(this.profileAvatarUrl(0), file, { headers: { ...this.getHeaders(), 'Content-Type': file.type } }).pipe(catchError(this.handleError));
  }

  changePassword(payload: ChangePasswordRequest): Observable<ChangePasswordResponse> {
    return this.http.put<ChangePasswordResponse>(`${this.baseUrl}/session/password`, payload, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  getSetupStatus(token: string): Observable<SetupStatus> {
    return this.http.get<SetupStatus>(`${this.baseUrl}/setup`, {
      headers: { ...this.getHeaders(), 'X-Vertep-Setup-Token': token },
    }).pipe(catchError(this.handleError));
  }

  getSetupHealth(token: string, setupAction?: SetupAction, selectedModules: string[] = []): Observable<SetupHealth> {
    return this.http.get<SetupHealth>(`${this.baseUrl}/setup/health`, {
      headers: { ...this.getHeaders(), 'X-Vertep-Setup-Token': token },
      params: setupAction ? { setup_action: setupAction, selected_modules: selectedModules.join(',') } : {},
    }).pipe(catchError(this.handleError));
  }

  completeSetup(token: string, payload: Record<string, unknown>): Observable<SetupCompleteResult> {
    return this.http.post<SetupCompleteResult>(`${this.baseUrl}/setup/complete`, payload, {
      headers: { ...this.getHeaders(), 'X-Vertep-Setup-Token': token },
    }).pipe(catchError(this.handleError));
  }
}
