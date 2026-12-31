import type { ReactNode } from "react"
import { Scores, settingsText } from "@/components/approval"
import { Facts, Raw, State, Table, type Tone } from "@/components/ui"
import type { Stop, StopStatus } from "@/lib/graph"
import { duration, number, plain, say, sentence } from "@/lib/words"

export const stopState: Record<StopStatus, [Tone, string]> = {
  waiting: ["waiting", "Not started"], running: ["busy", "Running"], needs_user: ["attention", "Needs you"], succeeded: ["good", "Done"],
  failed: ["attention", "Failed"], not_reached: ["off", "Not reached"],
}

const Findings = ({ findings }: { findings: any[] }) =>
  findings.length === 0 ? null : (
    <Table label="Findings" head={["Found", "Column", "Detail"]} rows={findings.map((f, i) => ({ key: String(i), cells: [say(f.kind), f.column ?? "", f.detail] }))} />
  )

/** What a stage found or made, in words. Anything unknown is still in the raw result below it. */
function Result({ stop }: { stop: Stop }): ReactNode {
  const r: any = stop.execution?.result
  if (stop.key === "evaluate") {
    const m: any = stop.measured?.result
    return (
      <>
        {r?.summary && <p>{r.summary}</p>}
        {m?.scores && <Scores scores={m.scores} metric={m.metric} />}
      </>
    )
  }
  if (!r) return null
  switch (stop.key) {
    case "clarify":
      if (r.status === "blocked") return <Findings findings={r.findings ?? []} />
      return <Facts facts={[["Goal", r.objective], ["Predicts", `${r.target_column}, in the table ${r.table}`], ["Measured by", say(r.metric)], ["Mistakes", r.error_costs], ["Assumed", plain(r.assumptions)]]} />
    case "discover":
    case "validate":
      return (
        <>
          <Findings findings={r.findings ?? []} />
          <Facts facts={[["Advice", plain(r.recommendations)], ["Columns left out", plain(r.excluded_columns) || "None"]]} />
        </>
      )
    case "check_data":
      return (
        <Facts facts={[
          ["Enough data", r.sufficient ? "Yes" : "No"], ["Rows", r.rows !== undefined && number(r.rows)], ["With a known outcome", r.rows_with_target !== undefined && number(r.rows_with_target)],
          ["Outcomes", r.classes?.map((c: any) => `${c.value}: ${number(c.count)}`).join(", ")], ["Reasons", plain(r.reasons)],
        ]} />
      )
    case "plan":
      return r.rationale && <p>{r.rationale}</p>
    case "propose":
      return <p>{r.summary}</p>
    case "snapshot":
      return <Facts facts={[["Rows", r.rows !== undefined && number(r.rows)], ["Columns", plain(r.columns?.map((c: any) => c.name))], ["Saved at", r.uri]]} />
    case "features":
      return r.code ? <pre className="overflow-x-auto bg-panel p-4 text-sm" tabIndex={0} aria-label="Code that prepares the columns">{r.code}</pre> : <p>The columns are used as they are.</p>
    case "train":
      return <Facts facts={[["Chosen", r.best_trial], ["Why", r.reason]]} />
    case "register":
      return <Facts facts={[["Model", r.model], ["Version", r.version]]} />
    case "deploy":
      return <Facts facts={[["In use", `Version ${r.version} of ${r.model}`], ["Replaced", r.replaced_version ? `Version ${r.replaced_version}` : "Nothing"]]} />
    case "monitor_setup":
      return <Facts facts={[["Checked every", `${r.check_every_hours} hours`], ["Alarm", `When more than ${Math.round(r.drift_share * 100)}% of the columns changed`]]} />
    default:
      return null
  }
}

export function StagePanel({ stop }: { stop: Stop }) {
  const [tone, word] = stopState[stop.status]
  const e = stop.execution
  const settings = settingsText(stop.settings)
  return (
    <section aria-label={say(stop.key)} aria-live="polite" className="grid content-start gap-5 [&>*]:min-w-0">
      <header className="grid gap-1">
        <h2>{say(stop.key)}</h2>
        <p className="flex flex-wrap gap-x-4 text-soft">
          <State tone={tone}>{word}</State>
          <span>{say(stop.owner)}</span>
          {e?.started_at && e.ended_at && <span>{duration(e.started_at, e.ended_at)}</span>}
          {(e?.attempt ?? 0) > 1 && <span>{e!.attempt} attempts</span>}
        </p>
      </header>
      <p>{stop.description}</p>
      {settings && <p className="text-soft">{sentence(settings)}</p>}
      <Result stop={stop} />
      {e?.result && <Raw title="Full result" value={stop.measured?.result ? { measured: stop.measured.result, judged: e.result } : e.result} />}
    </section>
  )
}
