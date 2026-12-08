export type JobStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
export type BatchStatus = JobStatus | 'partial_failure';

export interface Health {
  status: string;
  models: string;
  provider: string;
}

export interface ServerInfo {
  version: string;
  auth_required: boolean;
  api_token_required: boolean;
  admin_auth_required: boolean;
  admin_login_mode: 'admin_password' | 'api_token' | 'open';
  admin_session_ttl_seconds: number;
  provider: string;
  default_inpaint_model: string;
  inpaint_models: string[];
  v1_source_languages: string[];
  v1_target_languages: string[];
  v2_source_languages: string[];
  v2_target_languages: string[];
  auto_text_color: boolean;
  ocr_retry_enabled: boolean;
  default_fonts_by_lang: Record<string, string>;
  workflow_allow_commands: boolean;
  font_presets: { family: string; scripts: string[]; cached: boolean; auto_installable: boolean }[];
  custom_fonts: { id: string; family: string; filename: string; scripts: string[] }[];
  max_upload_bytes: number;
  max_batch_pages: number;
  max_batch_bytes: number;
}

export interface SessionInfo {
  authenticated: boolean;
  admin_auth_required: boolean;
  api_token_required: boolean;
  login_mode: 'admin_password' | 'api_token' | 'open';
  session_ttl_seconds: number;
}

export interface JobRecord {
  job_id: string;
  status: JobStatus;
  stage: string;
  created_at: string;
  updated_at: string;
  error?: string | null;
  detected_source_lang?: string | null;
  text_block_count?: number | null;
  result_url?: string | null;
}

export interface BatchPage {
  filename: string;
  status: string;
  detected_source_lang?: string | null;
  text_block_count?: number | null;
  error?: string | null;
}

export interface BatchRecord {
  batch_id: string;
  status: BatchStatus;
  total_pages: number;
  completed_pages: number;
  failed_pages: number;
  fail_fast: boolean;
  output_format: string;
  created_at: string;
  updated_at: string;
  error?: string | null;
  pages: BatchPage[];
  result_url?: string | null;
}

export interface Workflow {
  workflow_id: string;
  name: string;
  description: string;
  source_type: string;
  source_config: Record<string, unknown>;
  destination_type: string;
  destination_config: Record<string, unknown>;
  pipeline_config: Record<string, unknown>;
  trigger_type: string;
  trigger_config: Record<string, unknown>;
  enabled: boolean;
  last_run_at?: string | null;
  next_run_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowRun {
  run_id: string;
  workflow_id: string;
  workflow_name: string;
  status: string;
  trigger_reason: string;
  total_pages: number;
  completed_pages: number;
  failed_pages: number;
  destination_type: string;
  archive_format?: string | null;
  created_at: string;
  updated_at: string;
  error?: string | null;
  logs: string[];
  pages: { filename: string; source: string; status: string; detected_source_lang?: string|null; text_block_count?: number|null; destination_ref?: string|null; error?: string|null }[];
  result_url?: string | null;
}

export interface TokenRow {
  id: string;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at?: string | null;
}
