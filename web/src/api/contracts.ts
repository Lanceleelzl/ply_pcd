import type { TransformParameters } from '../coordinate-math';

export type ModelId = 'a' | 'b';
export type OutputDirection = 'a_to_b' | 'b_to_a';
export type Matrix4 = number[][];

export interface DatasetInfo {
  format: string;
  container: 'file' | 'sog' | 'zip';
  entrypoint: string;
  version?: string | number;
  xyz_capable: boolean;
  gaussian_capable: boolean;
  streaming_capable: boolean;
  xyz_status: 'pending' | 'ready' | 'failed';
  xyz_stage?: 'queued' | 'preparing_compute' | 'generating_preview' | 'ready' | 'failed';
  xyz_progress?: number;
  gaussian_status: 'pending' | 'ready' | 'failed' | 'not_available';
  gaussian_stage?: 'waiting' | 'converting' | 'ready' | 'failed' | 'not_available';
  gaussian_progress?: number | null;
  gaussian_error?: string;
  gaussian_cache_status?: 'not_requested' | 'queued' | 'converting' | 'ready' | 'failed';
  gaussian_cache_requested?: boolean;
  gaussian_cache_progress?: number | null;
  gaussian_cache_error?: string;
}

export interface RegistrationSession {
  status: string;
  error?: string;
  output_direction: OutputDirection;
  moving_model: 'auto' | ModelId;
  model_a_preview_url?: string;
  model_b_preview_url?: string;
  gaussian_a_url?: string;
  gaussian_b_url?: string;
  gaussian_a_filename?: string;
  gaussian_b_filename?: string;
  inputs?: {
    model_a_original_filename?: string;
    model_b_original_filename?: string;
    model_a_bytes?: number;
    model_b_bytes?: number;
    model_a_dataset?: DatasetInfo;
    model_b_dataset?: DatasetInfo;
  };
  business_transforms?: Record<ModelId, TransformParameters>;
  registrations?: Array<{
    job_id: string;
    status: string;
    result_url?: string;
    output_direction: OutputDirection;
    parameters: Record<string, number | boolean>;
  }>;
  metadata?: {
    recommended_moving_model: ModelId;
    models: Record<ModelId, {
      format: string;
      source_point_count: number;
      preview_point_count: number;
      origin: number[];
    }>;
  };
}

export interface RegistrationRequest {
  initial_moving_local_to_fixed_local: Matrix4;
  output_direction: OutputDirection;
  moving_model: 'auto' | ModelId;
  min_rms_decrease: number;
  sampling_limit: number;
  overlap: number;
  random_seed: number;
  adjust_scale: boolean;
  region_polygon?: [number, number][] | null;
  show_registration_progress: boolean;
  coordinate_space: 'business';
  initial_source: 'manual' | '4pcs' | '4pcs_adjusted';
}

export interface RegistrationResult {
  recommended_matrix: { name: string; formula: string; value: Matrix4 };
  moving_model: ModelId;
  moving_local_to_fixed_local: Matrix4;
  a_to_b: Matrix4;
  b_to_a: Matrix4;
  file_a_to_b?: Matrix4;
  file_b_to_a?: Matrix4;
  business_transforms?: Record<ModelId, { matrix: Matrix4 }>;
  coordinate_space?: 'file' | 'business';
  metrics: { final_rms: number; final_point_count: number; elapsed_seconds: number;
    scale?: number; region_moving_point_count?: number; region_fixed_point_count?: number;
    region_moving_coverage?: number; region_fixed_coverage?: number;
    full_moving_coverage?: number; full_fixed_coverage?: number; full_verification_distance?: number };
}

export interface RegistrationIteration {
  type: 'iteration';
  iteration: number;
  rms: number;
  point_count: number;
  elapsed_seconds: number;
  moving_local_to_fixed_local: Matrix4;
}

export interface CoarseRegistrationCandidate {
  moving_local_to_fixed_local: Matrix4;
  overlap: number;
  random_seed: number;
  moving_coverage: number;
  fixed_coverage: number;
  inlier_rms: number;
  score: number;
  validation_point_count: number;
}

export interface CoarseRegistrationResult {
  algorithm: 'cccorelib_4pcs';
  moving_model: ModelId;
  risk: 'none' | 'low_confidence' | 'ambiguous';
  moving_local_to_fixed_local: Matrix4;
  candidates: CoarseRegistrationCandidate[];
  metrics: {
    moving_coverage: number;
    fixed_coverage: number;
    inlier_rms: number;
    score: number;
    validation_point_count: number;
    elapsed_seconds: number;
  };
}

export interface HistoryItem {
  session_id: string;
  status?: string;
  has_registration_result?: boolean;
  created_at_unix?: number;
  updated_at_unix?: number;
  completed_at_unix?: number;
  source_expires_at_unix?: number;
  source_available: boolean;
  restartable: boolean;
  output_direction?: OutputDirection;
  models?: Record<ModelId, { filename?: string; format?: string; bytes?: number }>;
  recommended_matrix?: { name?: string; value?: number[][] };
  metrics?: { final_rms?: number; final_point_count?: number; elapsed_seconds?: number };
  stream_caches?: Partial<Record<ModelId, {
    status: 'not_requested' | 'queued' | 'converting' | 'ready' | 'failed' | 'unavailable';
    available: boolean;
    progress?: number | null;
    error?: string;
  }>>;
}

export interface CreateSessionInput {
  modelA: ModelUploadSelection;
  modelB: ModelUploadSelection;
  modelATransform: TransformParameters;
  modelBTransform: TransformParameters;
  outputDirection: OutputDirection;
  movingModel: 'auto' | ModelId;
  workspaceId: string;
}

export interface ModelUploadSelection {
  files: File[];
  shape: 'file' | 'directory' | 'host';
  label: string;
  bytes: number;
  hostSource?: { root_id: string; relative_path: string };
  streamCache?: boolean;
  streamCacheEligible?: boolean;
  paths?: string[];
}
