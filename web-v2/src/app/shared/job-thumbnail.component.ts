import { ChangeDetectionStrategy, Component, Input, signal } from '@angular/core';
import { Job } from '../core/models';

/** The picture that stands for a job: the first frame of the active storyboard, else its newest generated image. Same rule as CORE `_preview`. */
export function jobPreview(job: Job): string | null {
  const active = job.storyboards?.find(item => item.version === job.active_storyboard_version);
  const image = [...(job.artifacts ?? [])].reverse().find(item => item.kind !== 'input' && /^image\/(png|jpeg|webp)$/.test(item.mime_type));
  return active?.scenes.find(scene => scene.image_artifact_id)?.image_artifact_id ?? image?.artifact_id ?? null;
}

/** A frame of a job. The session cookie authorizes the image, CORE checks the brand; without an image nothing is drawn. */
@Component({
  selector: 'app-job-thumbnail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (artifactId && failed() !== artifactId) {
      <img class="aspect-video w-full rounded-md bg-muted object-cover" loading="lazy" alt="" data-testid="job-thumbnail"
           [src]="'/api/jobs/' + encode(jobId) + '/artifacts/' + encode(artifactId) + '/download'" (error)="failed.set(artifactId)">
    }
  `,
})
export class JobThumbnailComponent {
  @Input({ required: true }) jobId!: string;
  @Input() artifactId?: string | null;
  protected readonly failed = signal<string | null>(null);
  protected readonly encode = encodeURIComponent;
}
