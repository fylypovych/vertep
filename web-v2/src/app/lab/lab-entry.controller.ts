import { HttpClient } from '@angular/common/http';
import { Directive, OnInit, inject, signal } from '@angular/core';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';

/**
 * «Лабораторія» (#491 L2/L3): the LAB panel opens inside Vertep, in a frame.
 *
 * The page asks CORE (same origin, session cookie) for the panel address with a
 * short-lived signed assertion of the signed-in administrator and frames it; the LAB
 * lets only the connected Vertep frame it (frame-ancestors). «Відкрити окремо» keeps the
 * former full-page entry through `/api/lab/login`. The LAB panel's «Увійти через Vertep»
 * lands here too.
 */
@Directive()
export abstract class LabEntryController implements OnInit {
  private readonly http = inject(HttpClient);
  private readonly sanitizer = inject(DomSanitizer);
  readonly missing = signal(false);
  readonly frame = signal<SafeResourceUrl | null>(null);
  readonly separate = signal('');

  ngOnInit(): void {
    this.http.get<{ url: string | null; panel?: string }>('/api/lab/frame').subscribe({
      next: ({ url, panel }) => {
        // Only an https panel address from CORE is framed (the assertion rides in the fragment).
        if (!url || !panel || !/^https:\/\/[^\s"<>]+$/.test(url)) {
          this.missing.set(true);
          return;
        }
        this.separate.set('/api/lab/login?return_to=' + encodeURIComponent(panel + '/'));
        this.frame.set(this.sanitizer.bypassSecurityTrustResourceUrl(url));
      },
      error: () => this.missing.set(true),
    });
  }
}
