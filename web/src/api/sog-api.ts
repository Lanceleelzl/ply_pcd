import { apiFetch } from './api-auth';

export type SogBackendId = 'auto' | 'cpp-cuda' | 'js-gpu' | 'cpp-cpu' | 'js-cpu';
export type SogQualityId = 'balanced' | 'fast' | 'high';

export interface SogBackendOption {
  id: SogBackendId;
  label: string;
  available: boolean;
  status: 'verified' | 'candidate' | 'unavailable';
  detail: string;
}

export interface SogQualityOption {
  id: SogQualityId;
  label: string;
}

export interface SogGpuDiagnostic {
  status: 'ready' | 'driver_too_old' | 'cuda_runtime_missing' | 'non_nvidia' | 'unknown';
  gpu_name: string | null;
  driver_version: string | null;
  min_driver_version: string;
  message: string;
  action_label: string | null;
  action_url: string | null;
}

export interface SogCapabilities {
  recommended_backend: string;
  recommended_status: 'verified' | 'candidate' | 'unavailable';
  recommended_label: string;
  cuda_available: boolean;
  cuda_device: string | null;
  cpp_worker_available: boolean;
  lod_worker_available: boolean;
  js_fallback_available: boolean;
  gpu_diagnostic?: SogGpuDiagnostic;
  backends: SogBackendOption[];
  qualities: SogQualityOption[];
}

export interface StreamedSogGenerateOptions {
  backend?: SogBackendId;
  quality?: SogQualityId;
  lod_levels?: number;
  output_grant?: string | null;
}

export async function fetchSogCapabilities(refresh = false): Promise<SogCapabilities> {
  const query = refresh ? '?refresh=true' : '';
  const response = await apiFetch(`/api/v2/sog-capabilities${query}`);
  const body = await response.json() as SogCapabilities & { detail?: string };
  if (!response.ok) throw new Error(body.detail ?? `HTTP ${response.status}`);
  return body;
}
