import { type ReactNode, useState } from "react"
import { Link } from "react-router"
import type { ApprovalOut } from "@/api-types"
import { Button, Confirm, Facts, Field, Problem, Raw, Table } from "@/components/ui"
import { useDecide } from "@/lib/api"
import { money, percent, person, plain, say, score, time } from "@/lib/words"

const MAX_PLANS = 5

interface Asked {
  title: string
  yes: string
  no: string
  /** What happens after a no. */
  after: string
  content: ReactNode
}

export const settingsText = (settings: Record<string, unknown>) =>
  Object.entries(settings).map(([key, value]) => `${key.replaceAll("_", " ")}: ${plain(value)}`).join("; ")

export function PlanContent({ graph }: { graph: any }) {
  const { goal } = graph
  return (
    <div className="grid gap-5 [&>*]:min-w-0">
      <Facts facts={[
        ["Goal", goal.objective], ["Predicts", `${goal.target_column}, in the table ${goal.table}`], ["Measured by", say(goal.metric)],
        ["Must reach", goal.minimum_quality], ["Mistakes", goal.error_costs], ["Assumed", plain(goal.assumptions)],
        ["Not used for training", plain(graph.excluded_columns) || "Every column is used"], ["Why this plan", graph.rationale],
      ]} />
      <Table label="Stages of the plan" head={["Stage", "What happens", "Settings"]} rows={graph.stages.map((s: any) => ({
        key: s.key,
        cells: [
          <span key="k" className="font-semibold whitespace-nowrap">{say(s.key)}</span>,
          <span key="d">{s.description}{s.needs_approval && <strong> Asks you again.</strong>}</span>, settingsText(s.settings),
        ],
      }))} />
    </div>
  )
}

const who: Record<string, string> = { candidate: "This model", champion: "Model in use", baseline: "Guessing" }

export function Scores({ scores, metric }: { scores: Record<string, Record<string, number>>; metric: string }) {
  const rows = ["candidate", "champion", "baseline"].filter((key) => scores[key])
  const names = Object.keys(scores[rows[0]] ?? {}).sort((a, b) => Number(b === metric) - Number(a === metric))
  return (
    <Table label="Results on the test data" numeric={names.map((_, i) => i + 1)} head={["", ...names.map(say)]} rows={rows.map((key) => ({
      key, cells: [<span key="n" className="whitespace-nowrap">{who[key]}</span>, ...names.map((n) => n === metric
        ? <strong key={n}>{score(scores[key][n])}</strong> : scores[key][n] === undefined ? "" : score(scores[key][n]))],
    }))} />
  )
}

function describe({ kind, payload }: ApprovalOut): Asked {
  const args = payload.args ?? {}
  switch (kind) {
    case "plan":
      return {
        title: `Approve plan ${payload.version}`, yes: "Approve plan", no: "Reject and end the run", after: "The run ends. No model is trained.",
        content: <PlanContent graph={payload.graph} />,
      }
    case "deploy":
      return {
        title: `Put version ${args.version} of ${args.model} into use`, yes: "Put into use", no: "Do not use it",
        after: "The model stays stored, and the run ends. Nothing changes for predictions.",
        content: (
          <div className="grid gap-5 [&>*]:min-w-0">
            <p>{args.summary}</p>
            <Facts facts={[
              ["Replaces", args.replaces_version ? `Version ${args.replaces_version}` : "Nothing, this is the first version"],
              ["Tested on", `${args.test_rows} rows that no model was trained on`],
              ["Relies most on", plain(args.most_useful_columns?.map((c: any) => c.column))],
            ]} />
            {args.scores && <Scores scores={args.scores} metric={args.metric} />}
          </div>
        ),
      }
    case "start_retrain": {
      const { drift, quality } = args.report ?? {}
      return {
        title: `Train version ${args.version} of ${args.model} again`, yes: "Train again", no: "Keep the model as it is",
        after: "The model in use stays. The platform waits some days before it proposes this again.",
        content: (
          <div className="grid gap-5 [&>*]:min-w-0">
            <p>{args.advice?.summary}</p>
            <Facts facts={[
              ["Changed columns", plain(drift?.columns?.filter((c: any) => c.drifted).map((c: any) => c.column)) || "None"],
              ["Share of columns", drift?.drift_share !== undefined && `${percent(drift.drift_share)}, accepted up to ${percent(drift.limit)}`],
              ["Quality", quality?.now !== undefined && `${say(quality.metric)} was ${score(quality.before)} and is now ${score(quality.now)}`],
            ].filter(([, v]) => v) as [string, ReactNode][]} />
            <p>The same plan runs again on today's data. You are asked before a new model replaces this one.</p>
          </div>
        ),
      }
    }
    case "sampling":
      return {
        title: `Let agents read real rows from ${say(payload.connector ?? "")}`, yes: "Allow reading rows", no: "Do not allow",
        after: "The agents continue with statistics only.", content: <p>{payload.notice}</p>,
      }
    case "budget":
      return {
        title: "The run reached its limit", yes: "Raise the limit and continue", no: "End the run", after: "The run ends.",
        content: <Facts facts={[
          ["Spent", `${money(Number(payload.cost_used))} of ${money(Number(payload.cost_limit))}`],
          ["Tool calls", `${payload.steps_used} of ${payload.step_limit}`],
          ["New limits", `${money(Number(payload.new_cost_limit))} and ${payload.new_step_limit} tool calls`],
        ]} />,
      }
    case "stage_failed":
      return {
        title: `"${say(payload.stage)}" failed`, yes: "Try again", no: "End the run", after: "The run ends.",
        content: <Facts facts={[["Problem", payload.error], ["Attempts", payload.attempts]]} />,
      }
    case "worker_error":
      return {
        title: "The run stopped because of an error in the platform", yes: "Try again", no: "End the run", after: "The run ends.",
        content: <Facts facts={[["Problem", payload.error]]} />,
      }
    default:
      return { title: say(kind), yes: "Approve", no: "Reject", after: "This is not done.", content: <Facts facts={Object.entries(args).map(([k, v]) => [say(k), plain(v)])} /> }
  }
}

export function ApprovalCard({ approval, showRun = false }: { approval: ApprovalOut; showRun?: boolean }) {
  const decide = useDecide()
  const [comment, setComment] = useState("")
  const asked = describe(approval)
  const send = (approve: boolean, text = "") => decide.mutate({ id: approval.id, approve, comment: text })
  const canChange = approval.kind === "plan" && approval.payload.version < MAX_PLANS
  return (
    <article className="grid gap-5 border-2 border-signal p-4 sm:p-6 [&>*]:min-w-0" aria-label={asked.title}>
      <header className="grid gap-1">
        <h3 className="text-xl leading-tight break-words">{asked.title}</h3>
        <p className="text-soft">Asked {time(approval.requested_at)}{showRun && <>, for <Link to={`/runs/${approval.run_id}`}>{approval.request}</Link></>}</p>
      </header>
      {asked.content}
      <Raw title="Exactly what you approve" value={approval.payload} />
      <Problem error={decide.error} />
      <div className="flex flex-wrap gap-3">
        <Button look="danger" busy={decide.isPending} onClick={() => send(true)}>{asked.yes}</Button>
        <Confirm trigger={<Button disabled={decide.isPending}>{asked.no}</Button>} title={`${asked.no}?`} text={asked.after} action={asked.no} onConfirm={() => send(false)} />
      </div>
      {canChange && (
        <form className="grid gap-3 border-t border-line pt-5" onSubmit={(e) => { e.preventDefault(); send(false, comment.trim()) }}>
          <Field label="Or ask for a different plan" hint="The supervisor writes a new version, which you see before anything runs.">
            {(field) => <textarea {...field} rows={2} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="For example: only use the simple algorithm" />}
          </Field>
          <Button type="submit" className="w-fit" disabled={!comment.trim() || decide.isPending}>Ask for changes</Button>
        </form>
      )}
    </article>
  )
}

export function DecidedApprovals({ approvals, showRun = false }: { approvals: ApprovalOut[]; showRun?: boolean }) {
  return (
    <Table label="Answered approvals" head={["What", ...(showRun ? ["Run"] : []), "Answer", "By", "When", "Comment"]} rows={approvals.map((a) => ({
      key: a.id,
      cells: [
        describe(a).title, ...(showRun ? [<Link key="r" to={`/runs/${a.run_id}`}>{a.request}</Link>] : []),
        a.decision === "approved" ? "Approved" : "Rejected", person(a.decided_by), <span key="t" className="whitespace-nowrap">{a.decided_at && time(a.decided_at)}</span>, a.comment ?? "",
      ],
    }))} />
  )
}
