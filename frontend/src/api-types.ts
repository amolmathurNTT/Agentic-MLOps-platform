// Made by backend/api/typescript.py. Do not edit. To update: npm run types

export interface Alarm {
  name: string
  state: string
}

export interface ApprovalOut {
  id: string
  run_id: string
  request: string
  kind: string
  payload: Record<string, any>
  requested_at: string
  decision: "approved" | "rejected" | null
  decided_by: string | null
  comment: string | null
  decided_at: string | null
}

export interface Bucket {
  start: string
  predictions: number
  latency_ms: number | null
  latency_p95_ms: number | null
  errors: number | null
}

export interface CatalogOut {
  category: string
  impl: string
  required_permissions: Array<string>
  config_schema: Record<string, any>
}

export interface CheckOut {
  permission: string
  allowed: boolean
  detail: string
}

export interface ConnectorOut {
  id: string
  category: string
  impl: string
  status: "connected" | "needs_reconnect" | "failed"
  sampling_approved: boolean
  checks: Array<CheckOut>
}

export interface Decision {
  approve: boolean
  comment?: string
}

export interface EventOut {
  id: number
  agent: string
  kind: "thought_summary" | "tool_call" | "tool_result" | "handoff" | "error"
  payload: Record<string, any>
  tokens_in: number
  tokens_out: number
  cost: number
  ts: string
}

export interface ExperimentOut {
  run_id: string
  request: string
  created_at: string
  trigger: "user" | "retrain"
  metric: string
  trials: Array<TrialOut>
  test_scores: Record<string, any> | null
}

export interface ModelOut {
  id: string
  run_id: string | null
  model: string
  version: number
  status: "candidate" | "champion" | "archived"
  problem: string
  target: string
  metric: string
  metrics: Record<string, any>
  labels: Array<string>
  features: Array<string>
  approved_by: string | null
  created_at: string
  deployed_at: string | null
  can_roll_back: boolean
  example_url: string
  example_body: Record<string, any>
}

export interface MonitoredModel {
  id: string
  model: string
  version: number
  metric: string
  deployed_at: string | null
  check_every_hours: number | null
  drift_share_limit: number | null
  drift: ReportOut | null
  performance: ReportOut | null
  history: Array<ReportOut>
  service: Array<Bucket>
  alarms: Array<Alarm> | null
  outcomes: number
}

export interface NewConnector {
  impl: string
  config: Record<string, any>
}

export interface NewLogin {
  config: Record<string, any>
}

export interface NewRequest {
  text: string
}

export interface Outcome {
  entity_id: string
  actual: string
}

export interface Outcomes {
  rows: Array<Outcome>
}

export interface PlanOut {
  version: number
  goal: Record<string, any>
  excluded_columns: Array<string>
  stages: Array<PlanStage>
  rationale: string
  approved_by: string | null
  approved_at: string | null
}

export interface PlanStage {
  key: string
  purpose: string
  description: string
  owner: string
  depends_on: Array<string>
  settings: Record<string, any>
  needs_approval: boolean
}

export interface PlatformOut {
  aws_mode: "emulator" | "aws"
  llm_provider: string
  llm_model: string | null
  cost_limit: number
  step_limit: number
  tools: Array<ToolRule>
  data_requirements: Record<string, any>
  monitoring: Record<string, any>
  mlflow_url: string
}

export interface Problem {
  detail: string
}

export interface ProjectOut {
  id: string
  name: string
}

export interface QuestionOut {
  id: string
  run_id: string
  request: string
  agent: string
  text: string
  asked_at: string
  answer: string | null
  answered_by: string | null
  answered_at: string | null
}

export interface Reply {
  text: string
}

export interface ReportOut {
  id: string
  kind: "drift" | "performance"
  payload: Record<string, any>
  breached: boolean
  ts: string
}

export interface RolledBack {
  model: string
  version: number
  warning: string | null
}

export interface RunCreated {
  run_id: string
}

export interface RunOut {
  id: string
  request: string
  status: "queued" | "clarifying" | "discovering" | "awaiting_plan_approval" | "running" | "awaiting_approval" | "awaiting_answer" | "insufficient_data" | "failed" | "halted" | "cancelled" | "completed"
  trigger: "user" | "retrain"
  current_stage: string | null
  created_at: string
  ended_at: string | null
  message: string | null
  ended: boolean
  parent_run_id: string | null
  budget_limit: number
  budget_used: number
  step_limit: number
  steps_used: number
  plan: PlanOut | null
  stages: Array<StageOut>
  questions: Array<QuestionOut>
  approvals: Array<ApprovalOut>
  usage: Array<Usage>
}

export interface RunSummary {
  id: string
  request: string
  status: "queued" | "clarifying" | "discovering" | "awaiting_plan_approval" | "running" | "awaiting_approval" | "awaiting_answer" | "insufficient_data" | "failed" | "halted" | "cancelled" | "completed"
  trigger: "user" | "retrain"
  current_stage: string | null
  created_at: string
  ended_at: string | null
  message: string | null
  ended: boolean
}

export interface Saved {
  rows: number
}

export interface Service {
  name: string
  ok: boolean
  detail: string
}

export interface StageOut {
  stage_key: string
  owner: string
  status: "pending" | "running" | "succeeded" | "failed" | "skipped"
  attempt: number
  result: Record<string, any> | null
  started_at: string | null
  ended_at: string | null
}

export interface ToolRule {
  name: string
  tier: string
  agents: Array<string>
}

export interface TrialOut {
  name: string
  algorithm: string
  params: Record<string, any>
  scores: Record<string, any>
  chosen: boolean
  mlflow_url: string
}

export interface Usage {
  agent: string
  tool_calls: number
  tokens_in: number
  tokens_out: number
  cost: number
}
