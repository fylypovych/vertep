import { Injectable } from '@angular/core';
import { HttpClient, HttpContext } from '@angular/common/http';
import { BACKGROUND_REQUEST } from '../interceptors/auth.interceptor';
import { Observable, catchError, throwError } from 'rxjs';

export interface SecretStatus {
  secrets: Record<string, boolean>;
  values_exposed?: boolean;
}

export interface IntegrationStatusResponse {
  ollama: { status: string; http_status?: number; error?: string };
  comfyui: { status: string; http_status?: number; error?: string };
  publisher?: Record<string, { configured: boolean }>;
}

export interface TelegramStatus {
  configured: boolean;
  bot_username?: string;
  polling_enabled?: boolean;
  webhook_url?: string;
  allowed_chat_ids?: string;
  admin_chat_ids?: string;
}

export interface TelegramBotInfo {
  bot_username?: string;
  bot_id?: number;
  first_name?: string;
}

export interface ModelsResponse {
  models: Array<{ name: string; size: number; modified_at: string; digest: string }>;
  nodes?: ModelNodeInfo[];
  /** ok: the local list (possibly empty); unavailable: it could not be read (#461). */
  local_status?: 'ok' | 'unavailable' | 'not_configured' | 'not_selected';
  local_error?: string | null;
  /** The model text tasks use (administrator choice or the First Run Wizard model). */
  active?: string | null;
}

export interface ModelNodeInfo {
  node_name: string;
  role?: string;
  status?: string;
  desired_state?: string | null;
  models?: string[];
  model_count?: number;
  catalog_at?: string | null;
  catalog_age_seconds?: number | null;
  stale: boolean;
  ready: boolean;
  pending_command: boolean;
}

/** A tag of the Ollama library confirmed against the registry (core/ollama_catalog.json). */
export interface ModelCatalogEntry {
  name: string;
  family: string;
  parameters: string;
  download_bytes: number;
}

export interface ModelCatalog {
  source: string;
  verified_at: string;
  models: ModelCatalogEntry[];
}

/** A TTS runtime voice: ``id`` is sent to synthesis, ``name`` is shown (#455). */
export interface VoiceOption { id: string; name: string; gender?: 'male' | 'female' }

export interface VoiceCatalog {
  voices: VoiceOption[];
  default_voice: string;
  speed_range: { min: number; max: number };
  speed_unit?: string;
}

export interface ModelPullResponse {
  operation_id: string;
  status: string;
  progress: number;
  current_phase: string;
  error: string | null;
  result: any;
}

export interface ModelDeleteResponse {
  status: string;
}

export interface ProviderMatrixEntry {
  backend: string;
  options?: string[];
  env?: string;
  configured?: boolean;
  connection?: { endpoint: string | null; model: string | null; key_required: boolean; key_set: boolean } | null;
  [key: string]: unknown;
}

export interface ProviderMatrixResponse {
  matrix: Record<string, ProviderMatrixEntry>;
}

export interface ProviderSwitchResponse {
  /** RUNTIME_DEPLOYING: the local runtime was queued for the deployment executor first. */
  state?: string;
  local_runtime?: LocalEngineRuntime;
  worker_activation?: { status: string; nodes?: string[] };
  slot: string;
  backend: string;
  changed: boolean;
  env?: string;
  matrix: Record<string, ProviderMatrixEntry>;
  effective_engine?: EffectiveEngineConfig;
}

export interface EngineOption {
  id: string;
  label: string;
}

export interface EngineField {
  name: string;
  env: string | null;
  value: string | null;
  configured: boolean;
  secret: boolean;
}

export interface EffectiveEngineConfig {
  worker_activation?: { status: string; slot?: string };
  selected: string;
  effective: string;
  agree: boolean;
  label: string;
  config_revision: string;
  endpoint: string | null;
  secret: string | null;
  fields: EngineField[];
  required_fields?: Record<string, EngineField[]>;
  upstream_reference: string | null;
  ready: boolean;
  reason: string | null;
  probed: boolean;
  options: EngineOption[];
  /** The MoneyPrinterTurbo runtime shipped with Vertep (#456). */
  local_runtime?: LocalEngineRuntime;
  runtime_mode?: 'local' | 'external' | null;
  system_state: string;
  change_allowed: boolean;
  values_exposed: boolean;
}

export interface LocalEngineRuntime {
  supported: boolean;
  runtime?: string;
  endpoint?: string;
  in_plan?: boolean;
  deploying?: boolean;
  available?: boolean;
  reason?: string | null;
  deployment_state?: string | null;
  deployment_error?: string | null;
}

export interface OperationState {
  operation_id: string;
  status: string;
  progress: number;
  current_phase: string;
  model?: string;
  message?: string | null;
  error: string | null;
  result: any;
}

export interface WorkflowModeState {
  mode: 'static' | 'dynamic';
  default: 'static';
  dynamic_available: boolean;
  active_dynamic_jobs: number;
}

export interface PublishingSettings { public_url: string; }

export interface DispatchPolicy {
  worker_turn_timeout_seconds: number;
  require_self_test: boolean;
  allow_core_worker_execution: boolean;
  capability_nodes: Record<string, string[]>;
}

export interface RequestLimitSettings {
  max_request_mb: number;
  min_mb?: number;
  max_mb?: number;
  /** Largest file in the media library and largest knowledge book. */
  max_file_mb?: number;
  max_knowledge_mb?: number;
  max_file_mb_ceiling?: number;
  max_knowledge_mb_ceiling?: number;
}

export interface ShareSettings {
  enabled: boolean;
  share: string;
  /** Web UI accounts whose SMB credential is ready (captured at sign-in or password change). */
  users: string[];
}

export interface ComfyuiCheckpoints { available: boolean; installed: boolean; filename: string | null; models?: string[]; }

@Injectable({ providedIn: 'root' })
export class SettingsApiService {
  private baseUrl = '/api';

  constructor(private http: HttpClient) {}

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
    return throwError(() => err);
  }

  secrets(): Observable<SecretStatus> {
    return this.http.get<SecretStatus>(`${this.baseUrl}/settings/secrets`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  updateSecret(name: string, value: string): Observable<SecretStatus> {
    return this.http.put<SecretStatus>(`${this.baseUrl}/settings/secrets/${encodeURIComponent(name)}`, { value }, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  deleteSecret(name: string): Observable<SecretStatus> {
    return this.http.delete<SecretStatus>(`${this.baseUrl}/settings/secrets/${encodeURIComponent(name)}`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  integrations(): Observable<IntegrationStatusResponse> {
    return this.http.get<IntegrationStatusResponse>(`${this.baseUrl}/integrations`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  reconnectPublisher(channel: string): Observable<{ channel: string; reconnected: boolean; ready: boolean; configured?: boolean; missing_scopes?: string[]; error?: string }> {
    return this.http.post<{ channel: string; reconnected: boolean; ready: boolean; configured?: boolean; missing_scopes?: string[]; error?: string }>(`${this.baseUrl}/settings/publisher/${encodeURIComponent(channel)}/reconnect`, {}, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  telegramStatus(): Observable<TelegramStatus> {
    return this.http.get<TelegramStatus>(`${this.baseUrl}/telegram/status`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  telegramBotInfo(): Observable<TelegramBotInfo> {
    return this.http.get<TelegramBotInfo>(`${this.baseUrl}/telegram/bot-info`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  models(): Observable<ModelsResponse> {
    return this.http.get<ModelsResponse>(`${this.baseUrl}/system/models`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  selectActiveModel(name: string): Observable<{ active: string }> {
    return this.http.post<{ active: string }>(`${this.baseUrl}/system/models/active`, { name }, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  comfyuiCheckpoint(): Observable<ComfyuiCheckpoints> {
    return this.http.get<ComfyuiCheckpoints>(
      `${this.baseUrl}/system/models/comfyui-checkpoint`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  selectComfyuiCheckpoint(name: string): Observable<{ filename: string; installed: boolean }> {
    return this.http.post<{ filename: string; installed: boolean }>(
      `${this.baseUrl}/system/models/comfyui-checkpoint/select`, { name }, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  uploadComfyuiChunk(chunk: Blob, uploadId: string, offset: number, total: number, name: string): Observable<{ received: number; installed: boolean }> {
    return this.http.post<{ received: number; installed: boolean }>(
      `${this.baseUrl}/system/models/comfyui-checkpoint`, chunk, {
        headers: { ...this.getHeaders(), 'Content-Type': 'application/octet-stream' },
        params: { upload_id: uploadId, offset, total, name },
      }).pipe(catchError(this.handleError));
  }

  /** Ollama library tags available for download, separate from installed models. */
  modelCatalog(): Observable<ModelCatalog> {
    return this.http.get<ModelCatalog>(`${this.baseUrl}/system/models/catalog`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  modelNodes(): Observable<{ nodes: ModelNodeInfo[] }> {
    return this.http.get<{ nodes: ModelNodeInfo[] }>(`${this.baseUrl}/system/models/nodes`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  pullModel(name: string, node?: string): Observable<ModelPullResponse> {
    const body: Record<string, string> = { name };
    if (node) body['node'] = node;
    return this.http.post<ModelPullResponse>(`${this.baseUrl}/system/models/pull`, body, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  cancelPull(operationId: string): Observable<OperationState> {
    return this.http.post<OperationState>(`${this.baseUrl}/system/models/pull/${encodeURIComponent(operationId)}/cancel`, {}, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  operation(operationId: string): Observable<OperationState> {
    return this.http.get<OperationState>(`${this.baseUrl}/operations/${encodeURIComponent(operationId)}`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  deleteModel(name: string, node?: string): Observable<ModelDeleteResponse> {
    const params: Record<string, string> = node ? { node } : {};
    return this.http.delete<ModelDeleteResponse>(`${this.baseUrl}/system/models/${encodeURIComponent(name)}`, { params, headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  voices(): Observable<VoiceCatalog> {
    return this.http.get<VoiceCatalog>(`${this.baseUrl}/models/voices`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  previewVoice(payload: { text: string; voice?: string; speed?: number }): Observable<Blob> {
    return this.http.post(`${this.baseUrl}/models/voices/preview`, payload, {
      headers: this.getHeaders(), responseType: 'blob',
    }).pipe(catchError(this.handleError));
  }

  providers(): Observable<ProviderMatrixResponse> {
    return this.http.get<ProviderMatrixResponse>(`${this.baseUrl}/settings/providers`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  switchProvider(slot: string, backend: string, actor?: string): Observable<ProviderSwitchResponse> {
    return this.http.post<ProviderSwitchResponse>(
      `${this.baseUrl}/settings/providers/${encodeURIComponent(slot)}`,
      { backend, ...(actor ? { actor } : {}) },
      { headers: this.getHeaders() },
    ).pipe(catchError(this.handleError));
  }

  dispatchSettings(): Observable<DispatchPolicy> {
    return this.http
      .get<DispatchPolicy>(`${this.baseUrl}/settings/dispatch`, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  saveDispatchPolicy(payload: Partial<DispatchPolicy>): Observable<DispatchPolicy> {
    return this.http
      .put<DispatchPolicy>(`${this.baseUrl}/settings/dispatch`, payload, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  labPanel(): Observable<{ url: string | null }> {
    return this.http
      // A side read of the settings page: a refusal must not send the administrator to the login page.
      .get<{ url: string | null }>(`${this.baseUrl}/settings/lab-panel`, { headers: this.getHeaders(),
        context: new HttpContext().set(BACKGROUND_REQUEST, true) })
      .pipe(catchError(this.handleError));
  }

  labConnection(): Observable<{ connected: boolean; connected_at: string | null; panel_url: string | null }> {
    return this.http
      .get<{ connected: boolean; connected_at: string | null; panel_url: string | null }>(`${this.baseUrl}/lab/connection`,
        { headers: this.getHeaders(), context: new HttpContext().set(BACKGROUND_REQUEST, true) })
      .pipe(catchError(this.handleError));
  }

  labConnectionToken(): Observable<{ token: string; expires_at: string; core_certificate_sha256: string }> {
    return this.http
      .post<{ token: string; expires_at: string; core_certificate_sha256: string }>(`${this.baseUrl}/lab/connection-token`, {},
        { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  labDisconnect(): Observable<{ connected: boolean }> {
    return this.http
      .delete<{ connected: boolean }>(`${this.baseUrl}/lab/connection`, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  saveLabPanel(url: string): Observable<{ url: string | null }> {
    return this.http
      .put<{ url: string | null }>(`${this.baseUrl}/settings/lab-panel`, { url }, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  saveDispatchSettings(seconds: number): Observable<{ worker_turn_timeout_seconds: number }> {
    return this.http
      .put<{ worker_turn_timeout_seconds: number }>(`${this.baseUrl}/settings/dispatch`, { worker_turn_timeout_seconds: seconds }, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  publishingSettings(): Observable<PublishingSettings> {
    return this.http
      .get<PublishingSettings>(`${this.baseUrl}/settings/publishing`, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  requestLimitSettings(): Observable<RequestLimitSettings> {
    return this.http
      .get<RequestLimitSettings>(`${this.baseUrl}/settings/request-limit`, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  saveRequestLimitSettings(value: RequestLimitSettings): Observable<RequestLimitSettings> {
    return this.http
      .put<RequestLimitSettings>(`${this.baseUrl}/settings/request-limit`, value, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  savePublishingSettings(value: PublishingSettings): Observable<PublishingSettings> {
    return this.http
      .put<PublishingSettings>(`${this.baseUrl}/settings/publishing`, value, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  workflowMode(): Observable<WorkflowModeState> {
    return this.http
      .get<WorkflowModeState>(`${this.baseUrl}/settings/workflow-mode`, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  setWorkflowMode(mode: 'static' | 'dynamic'): Observable<WorkflowModeState> {
    return this.http
      .post<WorkflowModeState>(`${this.baseUrl}/settings/workflow-mode`, { mode }, { headers: this.getHeaders() })
      .pipe(catchError(this.handleError));
  }

  videoEngine(probe = false): Observable<EffectiveEngineConfig> {
    return this.http
      .get<EffectiveEngineConfig>(`${this.baseUrl}/settings/video-engine`, {
        headers: this.getHeaders(),
        params: { probe },
      })
      .pipe(catchError(this.handleError));
  }

  switchVideoEngine(backend: string, endpoint?: string, actor?: string, runtime?: 'local'): Observable<ProviderSwitchResponse> {
    return this.http.post<ProviderSwitchResponse>(
      `${this.baseUrl}/settings/providers/video_engine`,
      {
        backend,
        ...(endpoint ? { endpoint } : {}),
        ...(actor ? { actor } : {}),
        ...(runtime ? { runtime } : {}),
      },
      { headers: this.getHeaders() },
    ).pipe(catchError(this.handleError));
  }

  shareSettings(): Observable<ShareSettings> {
    return this.http.get<ShareSettings>(`${this.baseUrl}/settings/share`, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }

  saveShareSettings(value: { enabled: boolean }): Observable<ShareSettings> {
    return this.http.put<ShareSettings>(`${this.baseUrl}/settings/share`, value, { headers: this.getHeaders() }).pipe(catchError(this.handleError));
  }
}
