import type { RunOut, StageOut } from "@/api-types"

export type StopStatus = "waiting" | "running" | "needs_user" | "succeeded" | "failed" | "not_reached"

export interface Stop {
  key: string
  owner: string
  description: string
  settings: Record<string, unknown>
  dependsOn: string[]
  asksFirst: boolean
  status: StopStatus
  execution?: StageOut
  /** `evaluate` has a part done by the platform, which measures before the agent judges. */
  measured?: StageOut
}

const BEFORE_PLAN = [
  { key: "clarify", owner: "supervisor", description: "The supervisor agrees with you what to predict." },
  { key: "discover", owner: "discovery", description: "An agent looks for useful columns and problems." },
  { key: "check_data", owner: "platform", description: "The platform checks that there are enough rows with a known outcome." },
  { key: "plan", owner: "supervisor", description: "The supervisor writes the plan that you approve." },
]
const BEFORE_RETRAIN = [
  { key: "propose", owner: "supervisor", description: "The supervisor explains why the model should be trained again." },
  { key: "check_data", owner: "platform", description: "The platform checks that there are enough rows with a known outcome." },
]

/** Every stage of a run in order, whether it was reached or not. */
export function stops(run: RunOut): Stop[] {
  const executions = new Map(run.stages.map((s) => [s.stage_key, s]))
  const open = run.approvals.some((a) => a.decision === null)
  const first = run.trigger === "retrain" ? BEFORE_RETRAIN : BEFORE_PLAN
  const found: Stop[] = first.map((stage, i) => ({ ...stage, settings: {}, dependsOn: i ? [first[i - 1].key] : [], asksFirst: false, status: "waiting" }))
  for (const stage of run.plan?.stages ?? [])
    found.push({
      key: stage.key, owner: stage.owner, description: stage.description, settings: stage.settings, asksFirst: stage.needs_approval,
      dependsOn: stage.depends_on.length ? stage.depends_on : [first[first.length - 1].key], status: "waiting",
    })

  for (const stop of found) {
    stop.execution = executions.get(stop.key)
    if (stop.key === "evaluate") stop.measured = executions.get("measure")
    const latest = stop.execution ?? stop.measured
    if (stop.execution?.status === "succeeded") stop.status = "succeeded"
    else if (latest?.status === "failed") stop.status = "failed"
    else if (run.ended) stop.status = "not_reached"
    else if (latest) stop.status = run.status === "awaiting_answer" ? "needs_user" : run.status === "halted" ? "failed" : "running"
  }
  const kinds = new Set(run.approvals.filter((a) => a.decision === null).map((a) => a.kind))
  const mark = (key: string) => {
    const stop = found.find((s) => s.key === key)
    if (stop) stop.status = "needs_user"
  }
  if (!run.ended && open) {
    if (kinds.has("plan")) mark("plan")
    if (kinds.has("deploy")) mark("deploy")
    if (kinds.has("start_retrain")) mark("propose")
    if (kinds.has("sampling") && run.current_stage) mark(run.current_stage)
  }
  return found
}

export const STOP = { width: 288, height: 64, rowGap: 28, columnGap: 24 }

/** Top to bottom. Stages that do not depend on each other stand side by side. */
export function layout(all: Pick<Stop, "key" | "dependsOn">[]): Map<string, { x: number; y: number }> {
  const row = new Map<string, number>()
  for (const stop of all) row.set(stop.key, Math.max(-1, ...stop.dependsOn.map((d) => row.get(d) ?? -1)) + 1)
  const inRow = new Map<number, string[]>()
  for (const [key, r] of row) inRow.set(r, [...(inRow.get(r) ?? []), key])
  const widest = Math.max(1, ...[...inRow.values()].map((keys) => keys.length))
  const place = new Map<string, { x: number; y: number }>()
  for (const [r, keys] of inRow)
    keys.forEach((key, i) =>
      place.set(key, { x: (i + (widest - keys.length) / 2) * (STOP.width + STOP.columnGap), y: r * (STOP.height + STOP.rowGap) }))
  return place
}
