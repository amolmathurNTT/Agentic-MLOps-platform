/** Stands in for the platform API: answers by path, remembers what was sent, and lets a test send live events. */
import { QueryClientProvider } from "@tanstack/react-query"
import { render } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { vi } from "vitest"
import type { ApprovalOut, RunOut } from "@/api-types"
import { App } from "@/app"
import { makeQueryClient } from "@/lib/api"

export class FakeEvents {
  static all: FakeEvents[] = []
  onopen?: () => void
  onerror?: () => void
  closed = false
  private listeners: Record<string, (message: { data: string }) => void> = {}
  constructor(readonly url: string) {
    FakeEvents.all.push(this)
  }
  addEventListener(name: string, listener: (message: { data: string }) => void) {
    this.listeners[name] = listener
  }
  send(name: string, data: unknown = {}) {
    this.listeners[name]?.({ data: JSON.stringify(data) })
  }
  close() {
    this.closed = true
  }
}

type Answer = unknown | ((body: any) => unknown)

export class Refusal {
  constructor(readonly status: number, readonly detail: string) {}
}

export function platform(path: string, answers: Record<string, Answer>) {
  const sent: { key: string; body: any }[] = []
  const all: Record<string, Answer> = {
    "GET /projects": [{ id: "p1", name: "default" }], "GET /questions": [], "GET /approvals?status=pending": [], "GET /approvals?status=decided": [],
    "GET /platform/services": [], "GET /projects/p1/runs": [], "GET /projects/p1/connectors": [], ...answers,
  }
  FakeEvents.all = []
  vi.stubGlobal("EventSource", FakeEvents)
  vi.stubGlobal("fetch", async (url: string, { method = "GET", body }: RequestInit = {}) => {
    const key = `${method} ${url.replace("/api", "")}`
    const input = body ? JSON.parse(body as string) : undefined
    if (method !== "GET") sent.push({ key, body: input })
    if (!(key in all)) return new Response(JSON.stringify({ detail: `not prepared: ${key}` }), { status: 404 })
    const answer = typeof all[key] === "function" ? (all[key] as (body: any) => unknown)(input) : all[key]
    if (answer instanceof Refusal) return new Response(JSON.stringify({ detail: answer.detail }), { status: answer.status })
    return answer === undefined ? new Response(null, { status: 204 }) : new Response(JSON.stringify(answer))
  })
  render(<QueryClientProvider client={makeQueryClient()}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>)
  return { sent, answers: all }
}

const planStage = (key: string, depends_on: string[], more = {}) => ({ key, purpose: "", description: `Do ${key}`, owner: "platform", depends_on, settings: {}, needs_approval: false, ...more })

export const graph = {
  goal: { objective: "Call customers in time", table: "customers", target_column: "churned", metric: "average_precision", error_costs: "Missing one is worse", assumptions: [] },
  excluded_columns: ["cancel_date"], rationale: "Enough rows.",
  stages: [planStage("snapshot", []), planStage("split", ["snapshot"], { settings: { test_share: 0.2 } }), planStage("train", ["split"]), planStage("evaluate", ["train"]), planStage("deploy", ["evaluate"], { needs_approval: true })],
}
export const plan = { version: 1, approved_by: null, approved_at: null, ...graph }

export const approval = (kind: string, payload: Record<string, unknown>): ApprovalOut => ({
  id: `a-${kind}`, run_id: "r1", request: "predict churn", kind, payload, requested_at: "2026-12-30T10:00:00Z", decision: null, decided_by: null, comment: null, decided_at: null,
})

export const run = (change: Partial<RunOut> = {}): RunOut => ({
  id: "r1", request: "predict churn", status: "running", trigger: "user", current_stage: null, created_at: "2026-12-30T10:00:00Z", ended_at: null, message: null,
  ended: false, parent_run_id: null, budget_limit: 5, budget_used: 0.5, step_limit: 200, steps_used: 3, plan: null, stages: [], questions: [], approvals: [], usage: [], ...change,
})

export const done = (stage_key: string, result: Record<string, unknown> = {}, change = {}) => ({
  stage_key, owner: "platform", status: "succeeded" as const, attempt: 1, result, started_at: "2026-12-30T10:00:00Z", ended_at: "2026-12-30T10:00:05Z", ...change,
})
