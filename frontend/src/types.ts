export type RunStatus =
  | "QUEUED"
  | "RUNNING"
  | "AWAITING_APPROVAL"
  | "APPROVED"
  | "REJECTED"
  | "PAUSED_INFRA_ERROR"
  | "UNREPRODUCIBLE"
  | "ESCALATED_HUMAN";

export type HumanActionType =
  | "APPROVE"
  | "REJECT"
  | "REVISE"
  | "RETRY_FROM_CHECKPOINT";

export interface RunBudget {
  max_repair_attempts: number;
  max_schema_retries: number;
  max_infra_retries: number;
  max_revision_rounds: number;
  max_total_tokens: number;
  sandbox_timeout_sec: number;
}

export interface RunConfig {
  repo_path: string;
  bug_report: string;
  test_command: string;
  allow_test_edits: boolean;
  sandbox_image: string;
  budget: RunBudget;
}

export interface CreateRunResponse {
  run_id: string;
  status: RunStatus;
}

export interface TriageReport {
  failing_tests: string[];
  implicated_files: string[];
  symptom_summary: string;
}

export interface FixPlan {
  root_cause: string;
  allowed_files: string[];
  strategy: string;
  risk_level: "low" | "medium" | "high";
}

export interface VerificationResult {
  passed: boolean;
  pytest_output: string;
  ruff_output: string;
  duration_ms: number;
  exit_code: number;
  timed_out?: boolean;
}

export interface AgentError {
  node: string;
  error_type: string;
  message: string;
  recoverable: boolean;
  details?: Record<string, unknown>;
}

export interface AttemptRecord {
  attempt: number;
  patch_hash?: string | null;
  summary: string;
  passed: boolean;
  error?: string | null;
}

export interface TraceEvent {
  node: string;
  event_type: string;
  message: string;
  timestamp: string;
  latency_ms: number;
  tokens_delta: number;
}

export interface RunRecord {
  run_id: string;
  thread_id: string;
  status: RunStatus;
  config: RunConfig;
  model: string;
  created_at: string;
  updated_at: string;
  triage_report?: TriageReport | null;
  plan?: FixPlan | null;
  current_diff: string;
  verification_result?: VerificationResult | null;
  last_error?: AgentError | null;
  failed_node?: string | null;
  repair_attempt: number;
  revision_round: number;
  tokens_used: number;
  attempt_history: AttemptRecord[];
  export_patch_path?: string | null;
  export_branch_name?: string | null;
  duration_ms: number;
}

export interface RunDetailResponse extends RunRecord {
  events: TraceEvent[];
}

export interface HumanAction {
  action: HumanActionType;
  feedback?: string;
  create_branch?: boolean;
}

export interface ServiceHealth {
  ok: boolean;
  detail: string;
}

export interface HealthResponse {
  postgres: ServiceHealth;
  docker: ServiceHealth;
  ollama: ServiceHealth;
}

export interface BenchmarkCase {
  case_id?: string;
  id?: string;
  title?: string;
  name?: string;
  description?: string;
  repo_path?: string;
  bug_report?: string;
  test_command?: string;
  allow_test_edits?: boolean;
  file_names?: string[];
  [key: string]: unknown;
}
