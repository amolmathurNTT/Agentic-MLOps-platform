import { useState } from "react"
import { Link, useNavigate } from "react-router"
import type { RunSummary } from "@/api-types"
import { Button, Field, Loaded, Page, Problem, Section, State, Table, type Tone } from "@/components/ui"
import { useConnectors, useRuns, useStartRun } from "@/lib/api"
import { duration, needsUser, say, time } from "@/lib/words"

const EXAMPLES = ["Predict which customers will churn", "Predict how many support tickets a customer will open", "Predict which plan a new customer will choose"]

const tone = (run: RunSummary): Tone =>
  needsUser(run.status) || run.status === "failed" || run.status === "insufficient_data" ? "attention" : run.status === "completed" ? "good" : run.status === "cancelled" ? "off" : run.status === "queued" ? "waiting" : "busy"

export const RunState = ({ run }: { run: RunSummary }) => <State tone={tone(run)}>{say(run.status)}</State>

export function Home() {
  const [text, setText] = useState("")
  const runs = useRuns()
  const start = useStartRun()
  const connectors = useConnectors()
  const navigate = useNavigate()
  const missing = connectors.data && !connectors.data.some((c) => c.category === "data_source" && c.status === "connected")
  return (
    <Page title="What do you want to predict?" intro="Describe it in your own words. The agents ask when something is unclear, and nothing is trained or used before you approve it.">
      <form className="grid max-w-3xl gap-4" onSubmit={(e) => {
        e.preventDefault()
        start.mutate(text.trim(), { onSuccess: (run) => navigate(`/runs/${run.run_id}`) })
      }}>
        <Field label="Your request">
          {(field) => <textarea {...field} rows={3} maxLength={2000} required value={text} onChange={(e) => setText(e.target.value)} placeholder="Predict …" />}
        </Field>
        <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
          <span className="text-soft">Examples:</span>
          {EXAMPLES.map((example) => (
            <button key={example} type="button" className="min-h-11 text-left underline underline-offset-4" onClick={() => setText(example)}>{example}</button>
          ))}
        </div>
        {missing && <p className="border-l-4 border-signal bg-panel px-4 py-3">No data source is connected yet. <Link to="/connectors">Connect one first</Link>.</p>}
        <Problem error={start.error} />
        <Button type="submit" look="main" className="w-fit" busy={start.isPending} disabled={!text.trim() || !!missing}>Start</Button>
      </form>
      <Section title="Runs">
        <Loaded from={runs} empty="No runs yet. Your first request appears here.">
          {(list) => (
            <Table label="Runs" head={["Request", "State", "Started", "Took"]} rows={list.map((run) => ({
              key: run.id,
              cells: [
                <span key="r" className="block min-w-48"><Link to={`/runs/${run.id}`} className="font-semibold underline underline-offset-4">{run.request}</Link>{run.trigger === "retrain" && <span className="block text-soft">Train again, proposed by the platform</span>}</span>,
                <span key="s" className="whitespace-nowrap"><RunState run={run} /></span>, <span key="t" className="whitespace-nowrap">{time(run.created_at)}</span>,
                <span key="d" className="whitespace-nowrap">{run.ended_at && duration(run.created_at, run.ended_at)}</span>,
              ],
            }))} />
          )}
        </Loaded>
      </Section>
    </Page>
  )
}
