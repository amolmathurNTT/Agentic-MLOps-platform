import { Link, useParams, useSearchParams } from "react-router"
import type { RunOut } from "@/api-types"
import { Activity } from "@/components/activity"
import { ApprovalCard, DecidedApprovals, PlanContent } from "@/components/approval"
import { Pipeline } from "@/components/pipeline"
import { QuestionCard } from "@/components/question"
import { Button, Confirm, Loaded, Page, Problem, Section, Tabs } from "@/components/ui"
import { useCancel, useRun, useRunEvents, useServices } from "@/lib/api"
import { duration, money, person, say, time } from "@/lib/words"
import { RunState } from "@/pages/home"

export function Run() {
  const { id = "" } = useParams()
  return <Details key={id} id={id} />
}

function Details({ id }: { id: string }) {
  const run = useRun(id)
  const stream = useRunEvents(id)
  if (!run.data) return <Page title="Run"><Loaded from={run}>{() => null}</Loaded></Page>
  return <Content run={run.data} stream={stream} stale={run.error} />
}

function Content({ run, stream, stale }: { run: RunOut; stream: ReturnType<typeof useRunEvents>; stale: Error | null }) {
  const [params, setParams] = useSearchParams()
  const cancel = useCancel()
  const questions = run.ended ? [] : run.questions.filter((q) => q.answer === null)
  const approvals = run.ended ? [] : run.approvals.filter((a) => a.decision === null)
  const answered = run.questions.filter((q) => q.answer !== null)
  const decided = run.approvals.filter((a) => a.decision !== null)
  return (
    <Page
      title={run.request}
      intro={
        <p className="flex flex-wrap gap-x-5 gap-y-1">
          <RunState run={run} />
          {!run.ended && run.current_stage && run.status !== "clarifying" && run.status !== "discovering" && <span>{say(run.current_stage)}</span>}
          <span>Started {time(run.created_at)}{run.ended_at && `, took ${duration(run.created_at, run.ended_at)}`}</span>
          <span>{run.steps_used} of {run.step_limit} tool calls</span>
          <span>{money(run.budget_used)} of {money(run.budget_limit)}</span>
          {run.parent_run_id && <Link to={`/runs/${run.parent_run_id}`}>The run that made this model</Link>}
        </p>
      }
      actions={!run.ended && (
        <Confirm trigger={<Button busy={cancel.isPending}>Cancel run</Button>} title="Cancel this run?" action="Cancel run"
          text="The agents stop at their next step. A cancelled run cannot be continued. Models that are in use stay in use." onConfirm={() => cancel.mutate(run.id)} />
      )}
    >
      {stale && <Problem error={new Error(`This may be out of date. ${stale.message}`)} />}
      <Problem error={cancel.error} />
      {run.message && <p className="max-w-prose border-l-4 border-ink bg-panel px-4 py-3 break-words">{run.message.split(" Example: ")[0]}{run.message.includes(" Example: ") && <> <Link to="/models">See how to use it</Link>.</>}</p>}
      {!run.ended && questions.length + approvals.length === 0 && <NotRunning />}
      {questions.length + approvals.length > 0 && (
        <section aria-label="Waiting for you" className="grid gap-4 [&>*]:min-w-0">
          {questions.map((q) => <QuestionCard key={q.id} question={q} />)}
          {approvals.map((a) => <ApprovalCard key={a.id} approval={a} />)}
        </section>
      )}
      <Tabs value={params.get("show") ?? "pipeline"} onChange={(show) => setParams(show === "pipeline" ? {} : { show }, { replace: true })} tabs={[
        { key: "pipeline", label: "Pipeline", content: <Pipeline run={run} /> },
        { key: "activity", label: "Agent activity", content: <Activity run={run} stream={stream} /> },
        {
          key: "decisions", label: "Plan and answers", content: (
            <div className="grid gap-8 [&>*]:min-w-0">
              {run.plan ? (
                <Section title={`Plan, version ${run.plan.version}`} aside={<span className="text-soft">{run.plan.approved_at ? `Approved by ${person(run.plan.approved_by)}, ${time(run.plan.approved_at)}` : "Not approved"}</span>}>
                  <PlanContent graph={run.plan} />
                </Section>
              ) : <p className="text-soft">There is no plan yet.</p>}
              {answered.length > 0 && (
                <Section title="Your answers">
                  <dl className="grid gap-4">{answered.map((q) => <div key={q.id}><dt className="text-soft">{q.text}</dt><dd className="font-semibold break-words">{q.answer}</dd></div>)}</dl>
                </Section>
              )}
              {decided.length > 0 && <Section title="Your decisions"><DecidedApprovals approvals={decided} /></Section>}
            </div>
          ),
        },
      ]} />
    </Page>
  )
}

/** The run cannot move on without these two, which is easy to overlook on a local machine. */
function NotRunning() {
  const down = useServices().data?.filter((s) => !s.ok && ["Worker", "Agent service"].includes(s.name)) ?? []
  if (down.length === 0) return null
  return <Problem error={new Error(down.map((s) => `${s.name}: ${s.detail}.`).join(" "))} />
}
