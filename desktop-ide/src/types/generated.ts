// Auto-generated TypeScript types for BEAST
// DO NOT EDIT MANUALLY
// Generated at 2026-11-18T13:34:10.981600

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceReadRangeArgs
 * Generated at 2026-11-18T13:34:10.981620
 */
export interface WorkspaceReadRangeArgs {
  /** File path relative to workspace root */
  path: string;
  /** Starting line number (1-indexed) */
  start_line: number;
  /** Number of lines to read */
  line_count: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceReadRangeResult
 * Generated at 2026-11-18T13:34:10.981641
 */
export interface WorkspaceReadRangeResult {
  path: string;
  content: string;
  start_line: number;
  line_count: number;
  sha256: string;
  truncated?: boolean;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceListArgs
 * Generated at 2026-11-18T13:34:10.981653
 */
export interface WorkspaceListArgs {
  /** Directory path (empty = root) */
  path?: string;
  include_hidden?: boolean;
  max_depth?: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceListResult
 * Generated at 2026-11-18T13:34:10.981660
 */
export interface WorkspaceListResult {
  files: Array<Record<string, any>>;
  total: number;
  truncated?: boolean;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceSearchTextArgs
 * Generated at 2026-11-18T13:34:10.981694
 */
export interface WorkspaceSearchTextArgs {
  query: string;
  /** Search root */
  path?: string;
  include_pattern?: string | null;
  exclude_pattern?: string | null;
  max_results?: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorkspaceSearchTextResult
 * Generated at 2026-11-18T13:34:10.981717
 */
export interface WorkspaceSearchTextResult {
  matches: Array<Record<string, any>>;
  total: number;
  truncated?: boolean;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeBindArgs
 * Generated at 2026-11-18T13:34:10.981741
 */
export interface WorktreeBindArgs {
  /** Branch name */
  branch: string;
  base_commit?: string | null;
  execution_target?: "local" | "ssh" | "container";
  execution_target_payload?: Record<string, any> | null;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeBindResult
 * Generated at 2026-11-18T13:34:10.981777
 */
export interface WorktreeBindResult {
  task_id: string;
  worktree_root: string;
  branch: string;
  base_commit: string;
  execution_target: "local" | "ssh" | "container";
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeWriteFileArgs
 * Generated at 2026-11-18T13:34:10.981786
 */
export interface WorktreeWriteFileArgs {
  /** Path relative to worktree root */
  path: string;
  content: string;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeWriteFileResult
 * Generated at 2026-11-18T13:34:10.981791
 */
export interface WorktreeWriteFileResult {
  path: string;
  sha256: string;
  bytes_written: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeReplaceExactArgs
 * Generated at 2026-11-18T13:34:10.981797
 */
export interface WorktreeReplaceExactArgs {
  path: string;
  /** Exact text to replace */
  old_text: string;
  /** Replacement text */
  new_text: string;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeReplaceExactResult
 * Generated at 2026-11-18T13:34:10.981803
 */
export interface WorktreeReplaceExactResult {
  path: string;
  old_sha256: string;
  new_sha256: string;
  bytes_changed: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeVerifyArgs
 * Generated at 2026-11-18T13:34:10.981809
 */
export interface WorktreeVerifyArgs {
  /** Command as argv array */
  command: Array<string>;
  timeout_seconds?: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeVerifyResult
 * Generated at 2026-11-18T13:34:10.981820
 */
export interface WorktreeVerifyResult {
  returncode: number;
  stdout: string;
  stderr: string;
  duration_ms: number;
  sha256: string;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeSourcePlanDraftArgs
 * Generated at 2026-11-18T13:34:10.981827
 */
export interface WorktreeSourcePlanDraftArgs {
  description: string;
  files: Array<Record<string, string>>;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.WorktreeSourcePlanDraftResult
 * Generated at 2026-11-18T13:34:10.981845
 */
export interface WorktreeSourcePlanDraftResult {
  draft_id: string;
  preview: string;
  requires_approval?: boolean;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.AgentRunArgs
 * Generated at 2026-11-18T13:34:10.981852
 */
export interface AgentRunArgs {
  session_id: string;
  objective: string;
  mode?: "agent" | "edit" | "implementer" | "analysis" | "chat" | "ask";
  provider?: string | null;
  model?: string | null;
  context_files?: Array<string>;
  max_tokens?: number;
  simulate?: boolean;
  launch_strategy?: string | null;
  approval_timeout_seconds?: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.AgentRunResult
 * Generated at 2026-11-18T13:34:10.981894
 */
export interface AgentRunResult {
  run_id: string;
  session_id: string;
  state: "created" | "planning" | "executing" | "completed" | "failed" | "blocked" | "cancelled";
  turn?: number;
  max_turns?: number;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.AgentDecision
 * Generated at 2026-11-18T13:34:10.981908
 */
export interface AgentDecision {
  decision_type: "tool" | "complete" | "blocked";
  tool_id?: string | null;
  arguments?: Record<string, any> | null;
  summary?: string | null;
  blocker?: string | null;
  rationale?: string | null;
  approval_id?: string | null;
  execution_target?: "local" | "ssh" | "container";
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.AgentObservation
 * Generated at 2026-11-18T13:34:10.981963
 */
export interface AgentObservation {
  observation_id: string;
  tool_id: string;
  status: "completed" | "failed";
  error?: string | null;
  duration_ms: number;
  result?: Record<string, any> | null;
  arguments?: Record<string, any> | null;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.AgentRunState
 * Generated at 2026-11-18T13:34:10.982006
 */
export interface AgentRunState {
  run_id: string;
  session_id: string;
  objective: string;
  mode: string;
  provider: string;
  model: string;
  state: string;
  turn: number;
  max_turns: number;
  observations: Array<AgentObservation>;
  last_decision?: AgentDecision | null;
  error?: string | null;
  budget?: Record<string, any>;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.ApprovalRequest
 * Generated at 2026-11-18T13:34:10.982044
 */
export interface ApprovalRequest {
  request_id: string;
  run_id: string;
  tool_id: string;
  arguments: Record<string, any>;
  execution_target: "local" | "ssh" | "container";
  execution_target_payload?: Record<string, any> | null;
  risk?: "low" | "medium" | "high" | "critical";
  reason?: string;
  expires_at?: any | null;
}

/**
 * Auto-generated from app.kernel.agents.zod_schemas.ApprovalResponse
 * Generated at 2026-11-18T13:34:10.982087
 */
export interface ApprovalResponse {
  request_id: string;
  approved: boolean;
  reason?: string | null;
  modified_arguments?: Record<string, any> | null;
}
