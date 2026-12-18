import { Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { BaseApiService } from './base-api.service';
import { Worker, NodeDetail, RegistrationTokenResponse, NodeActionPayload, NodeRegisterResponse, NodeActionResponse, NodeRevokeResponse, WorkersHealthResponse, NodeSystemStatusResponse, SystemModulesResponse, ModulesUpdateResponse } from '../models';

@Injectable({ providedIn: 'root' })
export class WorkersApiService {
  private h = () => this.base.headers();
  constructor(private http: HttpClient, private base: BaseApiService) {}

  list(): Observable<Worker[]> {
    return this.http.get<Worker[]>(`${this.base.url}/workers`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  health(): Observable<WorkersHealthResponse> {
    return this.http.get<WorkersHealthResponse>(`${this.base.url}/workers/health`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  heartbeat(payload: { node_name: string; vram_mb?: number; [k: string]: unknown }): Observable<NodeActionResponse> {
    return this.http.post<NodeActionResponse>(`${this.base.url}/workers/heartbeat`, payload, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  getNode(nodeId: string): Observable<NodeDetail> {
    return this.http.get<NodeDetail>(`${this.base.url}/nodes/${this.base.enc(nodeId)}`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  nodeStatus(nodeName: string): Observable<NodeSystemStatusResponse> {
    return this.http.get<NodeSystemStatusResponse>(`${this.base.url}/node/status/${this.base.enc(nodeName)}`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  generateToken(): Observable<RegistrationTokenResponse> {
    return this.http.post<RegistrationTokenResponse>(`${this.base.url}/nodes/registration-tokens`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  action(nodeId: string, payload: NodeActionPayload): Observable<NodeActionResponse> {
    return this.http.post<NodeActionResponse>(`${this.base.url}/nodes/${this.base.enc(nodeId)}/actions`, payload, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  revoke(nodeId: string): Observable<NodeRevokeResponse> {
    return this.http.post<NodeRevokeResponse>(`${this.base.url}/nodes/${this.base.enc(nodeId)}/revoke`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  renew(nodeId: string, csr: string): Observable<NodeRegisterResponse> {
    return this.http.post<NodeRegisterResponse>(`${this.base.url}/nodes/${this.base.enc(nodeId)}/renew`, { csr }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  nodes(): Observable<Worker[]> {
    return this.http.get<Worker[]>(`${this.base.url}/nodes`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  systemModules(): Observable<SystemModulesResponse> {
    return this.http.get<SystemModulesResponse>(`${this.base.url}/system/modules`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  updateSystemModules(selected_modules: string[]): Observable<ModulesUpdateResponse> {
    return this.http.post<ModulesUpdateResponse>(`${this.base.url}/system/modules`, { selected_modules }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  updateCapabilities(nodeId: string, allowedCapabilities: string[]): Observable<NodeDetail> {
    return this.http.put<NodeDetail>(`${this.base.url}/nodes/${this.base.enc(nodeId)}/capabilities`, { allowed_capabilities: allowedCapabilities }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
}
