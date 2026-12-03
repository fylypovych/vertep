import type { Brand, BrandPublicationPolicy } from '../core/models';

interface BrandEditorForm {
  id: string;
  name: string;
  enabled: boolean;
  publicationPolicy: BrandPublicationPolicy;
  watermarkPath: string;
}

export function brandEditorForm(brand?: Brand): BrandEditorForm {
  const watermark = brand?.metadata?.['watermark'];
  return {
    id: brand?.id ?? '',
    name: brand?.name ?? '',
    enabled: brand?.enabled ?? true,
    publicationPolicy: brand?.publication_policy ?? 'approval_required',
    watermarkPath: typeof watermark === 'string' ? watermark : '',
  };
}

export function brandEditorPayload(form: BrandEditorForm, brand: Brand | null): Brand {
  const metadata = { ...brand?.metadata };
  if (form.watermarkPath !== brandEditorForm(brand ?? undefined).watermarkPath) {
    const path = form.watermarkPath.trim();
    if (path) metadata['watermark'] = path;
    else delete metadata['watermark'];
  }
  return {
    id: form.id,
    name: form.name,
    enabled: form.enabled,
    publication_policy: form.publicationPolicy,
    metadata,
    publishing: brand?.publishing ?? {},
  };
}
