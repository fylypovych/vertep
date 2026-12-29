import { Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { BaseApiService } from './base-api.service';
import { Job, JobCreate, JobUpdate, JobEvent, JobPage, JobListQuery, ArtifactRecord, ArtifactVerifyResponse, DeadLetterTask, QueueState, ScheduledJob, OperationAck } from '../models';

@Injectable({ providedIn: 'root' })
export class JobsApiService {
  private h = () => this.base.headers();
  constructor(private http: HttpClient, private base: BaseApiService) {}

  list(): Observable<Job[]> {
    return this.http.get<Job[]>(`${this.base.url}/jobs`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  listPage(query: JobListQuery = {}): Observable<JobPage> {
    const params = new URLSearchParams();
    if (query.statusGroup) params.set('status_group', query.statusGroup);
    if (query.search) params.set('search', query.search);
    if (query.page) params.set('page', String(query.page));
    if (query.perPage) params.set('per_page', String(query.perPage));
    const qs = params.toString();
    return this.http.get<JobPage>(`${this.base.url}/jobs${qs ? '?' + qs : ''}`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  events(jobId: string): Observable<JobEvent[]> {
    return this.http.get<JobEvent[]>(`${this.base.url}/jobs/${this.base.enc(jobId)}/events`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  get(jobId: string): Observable<Job> {
    return this.http.get<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  create(payload: JobCreate): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs`, payload, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  update(jobId: string, payload: JobUpdate): Observable<Job> {
    return this.http.patch<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}`, payload, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  delete(jobId: string): Observable<{ deleted: string }> {
    return this.http.delete<{ deleted: string }>(`${this.base.url}/jobs/${this.base.enc(jobId)}`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  pause(jobId: string, revision?: string): Observable<Job> {
    const headers = revision ? this.h().set('If-Match', revision) : this.h();
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/pause`, {}, { headers }).pipe(catchError(this.base.handleError));
  }
  resume(jobId: string, revision?: string): Observable<Job> {
    const headers = revision ? this.h().set('If-Match', revision) : this.h();
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/resume`, {}, { headers }).pipe(catchError(this.base.handleError));
  }
  retry(jobId: string, revision?: string): Observable<Job> {
    const headers = revision ? this.h().set('If-Match', revision) : this.h();
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/retry`, {}, { headers }).pipe(catchError(this.base.handleError));
  }
  regenerate(jobId: string): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/regenerate`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  cancel(jobId: string, revision?: string): Observable<Job> {
    const headers = revision ? this.h().set('If-Match', revision) : this.h();
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/cancel`, {}, { headers }).pipe(catchError(this.base.handleError));
  }
  approve(jobId: string, version: number): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/approve`, { expected_version: version }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  publish(jobId: string, channels?: string[]): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/publish`,
      channels ?? [], { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  artifacts(jobId: string): Observable<{ job_id: string; artifacts: ArtifactRecord[] }> {
    return this.http.get<{ job_id: string; artifacts: ArtifactRecord[] }>(`${this.base.url}/jobs/${this.base.enc(jobId)}/artifacts`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  verifyArtifacts(jobId: string): Observable<ArtifactVerifyResponse> {
    return this.http.post<ArtifactVerifyResponse>(`${this.base.url}/jobs/${this.base.enc(jobId)}/artifacts/verify`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  downloadArtifact(jobId: string, artifactId: string): Observable<Blob> {
    return this.http.get(`${this.base.url}/jobs/${this.base.enc(jobId)}/artifacts/${this.base.enc(artifactId)}/download`, { headers: this.h(), responseType: 'blob' }).pipe(catchError(this.base.handleError));
  }
  uploadArtifact(jobId: string, folder: string, filename: string, file: File): Observable<ArtifactRecord> {
    const form = new FormData(); form.append('file', file);
    return this.http.put<ArtifactRecord>(`${this.base.url}/jobs/${this.base.enc(jobId)}/uploads/${this.base.enc(folder)}/${this.base.enc(filename)}`, form, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  exportJob(jobId: string): Observable<Blob> {
    return this.http.get(`${this.base.url}/jobs/${this.base.enc(jobId)}/export`, { headers: this.h(), responseType: 'blob' }).pipe(catchError(this.base.handleError));
  }
  importProject(file: File): Observable<Job> {
    const form = new FormData(); form.append('file', file);
    return this.http.post<Job>(`${this.base.url}/projects/import`, form, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  deadLetter(): Observable<DeadLetterTask[]> {
    return this.http.get<DeadLetterTask[]>(`${this.base.url}/tasks/dead-letter`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  retryDeadLetter(taskId: string): Observable<OperationAck> {
    return this.http.post<OperationAck>(`${this.base.url}/tasks/dead-letter/${this.base.enc(taskId)}/retry`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  queueState(): Observable<QueueState> {
    return this.http.get<QueueState>(`${this.base.url}/tasks/queue`, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  approveStoryboard(jobId: string, version: number, imageVersion?: number): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/approve`, { version, image_version: imageVersion, actor: 'web-v2' }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  rejectStoryboard(jobId: string, version: number): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/reject`, { version, actor: 'web-v2' }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  regenerateStoryboard(jobId: string, version: number, revision?: string): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/regenerate`, { version, actor: 'web-v2', revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  approveImageStoryboard(jobId: string, version: number, imageVersion?: number): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/images/approve`, { version, image_version: imageVersion, actor: 'web-v2' }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  revisionImageStoryboard(jobId: string, version: number, opts: { scene_indexes?: number[]; revision?: string; image_version?: number } = {}): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/images/revision`, { version, image_version: opts.image_version, actor: 'web-v2', scene_indexes: opts.scene_indexes, revision: opts.revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  regenerateImageStoryboard(jobId: string, version: number, revision?: string, imageVersion?: number): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/storyboards/images/regenerate`, { version, image_version: imageVersion, actor: 'web-v2', revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  approveScript(jobId: string, version: number, actor = 'web-v2'): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/script/approve`, { actor, expected_version: version }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  requestScriptRevision(jobId: string, revision: string, actor = 'web-v2'): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/script/revision`, { actor, revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  regenerateScript(jobId: string, revision?: string, actor = 'web-v2'): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/script/regenerate`, { actor, revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  approveVideo(jobId: string, expectedVideoVersion: number, expectedSha256?: string, actor = 'web-v2'): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/video/approve`,
      { actor, expected_video_version: expectedVideoVersion, expected_sha256: expectedSha256 ?? null },
      { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  requestVideoRevision(jobId: string, revision: string, actor = 'web-v2'): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/video/revision`, { actor, revision }, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
  regenerateVideo(jobId: string): Observable<Job> {
    return this.http.post<Job>(`${this.base.url}/jobs/${this.base.enc(jobId)}/video/regenerate`, {}, { headers: this.h() }).pipe(catchError(this.base.handleError));
  }
}
