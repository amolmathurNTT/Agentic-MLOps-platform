import { useEffect, useState } from "react"
import type { MonitoredModel, ReportOut } from "@/api-types"
import { Columns, LimitBars } from "@/components/charts"
import { Button, Facts, Field, Loaded, Note, Page, Problem, Section, State, Table } from "@/components/ui"
import { useCheckNow, useMonitoring, usePlatform, useUpload } from "@/lib/api"
import { readOutcomes } from "@/lib/csv"
import { milliseconds, number, percent, say, score, time } from "@/lib/words"

export function Monitoring() {
  const [days, setDays] = useState(1)
  return (
    <Page title="Monitoring" intro="Compares recent predictions with the data each model was trained on. When too much has changed, the platform proposes to train again."
      actions={
        <div className="w-44"><Field label="Service, period">
          {(field) => <select {...field} value={days} onChange={(e) => setDays(Number(e.target.value))}><option value={1}>Last 24 hours</option><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option></select>}
        </Field></div>
      }>
      <Loaded from={useMonitoring(days)} empty="No model is in use yet.">{(models) => <>{models.map((m) => <Model key={m.id} model={m} days={days} />)}</>}</Loaded>
    </Page>
  )
}

const result = ({ kind, payload, breached }: ReportOut) =>
  payload.skipped ?? (kind === "drift" ? `${percent(payload.drift_share)} of the columns changed${breached ? `, more than ${percent(payload.limit)}` : ""}`
    : `${say(payload.metric)} ${score(payload.now)}, was ${score(payload.before)}`)

function Model({ model, days }: { model: MonitoredModel; days: number }) {
  const check = useCheckNow()
  const psiLimit = usePlatform().data?.monitoring.psi_limit as number | undefined
  const newest = model.history[0]?.id
  const [before, setBefore] = useState<string | undefined | null>(null) // the newest report when the button was pressed
  const waiting = before !== null && before === newest
  useEffect(() => {
    if (!waiting) return
    const timer = setTimeout(() => setBefore(null), 120_000)
    return () => clearTimeout(timer)
  }, [waiting])
  const { drift, performance: quality } = model
  const when = (start: string) => new Date(start).toLocaleString("en-GB", days === 1 ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short", timeZone: "UTC" })
  const errors = model.service.some((b) => b.errors !== null)
  const failed = model.service.reduce((sum, b) => sum + (b.errors ?? 0), 0)
  return (
    <Section title={`${model.model}, version ${model.version}`} aside={
      <Button busy={check.isPending || waiting} disabled={model.check_every_hours === null} onClick={() => { setBefore(newest); check.mutate(model.id, { onError: () => setBefore(null) }) }}>{waiting ? "Checking" : "Check now"}</Button>
    }>
      <Problem error={check.error} />
      <Facts facts={[
        ["Checked", model.check_every_hours === null ? "Not set up yet" : `Every ${model.check_every_hours} hours${model.history[0] ? `, last ${time(model.history[0].ts)}` : ""}`],
        ["Data", drift ? <State key="d" tone={drift.breached ? "attention" : "good"}>{result(drift)}</State> : "Not measured yet"],
        ["Quality", quality ? <State key="q" tone={quality.breached ? "attention" : "good"}>{result(quality)}</State> : "Not measured yet. It needs predictions with a known outcome."],
        ["Known outcomes", number(model.outcomes)],
        ["Alarms right now", model.alarms === null ? "AWS cannot be reached" : model.alarms.map((a) => `${a.name === "DriftShare" ? "Drift" : "Errors"}: ${a.state === "ALARM" ? "raised" : a.state === "OK" ? "quiet" : "no data yet"}`).join(", ")],
      ]} />
      {drift && psiLimit !== undefined && (
        <div className="grid gap-3">
          <h3>Change per column, {number(drift.payload.rows)} recent predictions</h3>
          <LimitBars label="Change per column" limit={psiLimit} limitName="a column counts as changed (population stability index)" overWord="Changed" format={(v) => v.toFixed(2)}
            bars={drift.payload.columns.toSorted((a: any, b: any) => b.psi - a.psi).map((c: any) => ({ key: c.column, value: c.psi, over: c.drifted }))} />
        </div>
      )}
      <h3>Service</h3>
      <div className="grid gap-8 lg:grid-cols-3">
        <Columns title="Predictions" when={when} format={number} points={model.service.map((b) => ({ start: b.start, value: b.predictions }))} />
        <Columns title="Time to answer" when={when} format={milliseconds} points={model.service.map((b) => ({ start: b.start, value: b.latency_ms, more: b.latency_p95_ms === null ? undefined : `95% within ${milliseconds(b.latency_p95_ms)}` }))} />
        {errors ? <Columns title={`Failed requests${failed ? "" : ", none"}`} alarming when={when} format={number} points={model.service.map((b) => ({ start: b.start, value: b.errors }))} />
          : <p className="text-soft">Failed requests are counted in CloudWatch, which cannot be reached.</p>}
      </div>
      <details>
        <summary className="flex min-h-11 w-fit cursor-pointer items-center underline underline-offset-4">Service as a table</summary>
        <Table label="Service" numeric={[1, 2, 3, 4]} head={["From", "Predictions", "Middle time", "95% within", "Failed"]} rows={model.service.filter((b) => b.predictions || b.errors).map((b) => ({
          key: b.start, cells: [when(b.start), number(b.predictions), b.latency_ms === null ? "" : milliseconds(b.latency_ms), b.latency_p95_ms === null ? "" : milliseconds(b.latency_p95_ms), b.errors ?? "Unknown"],
        }))} />
      </details>
      {model.history.length > 0 && (
        <>
          <h3>Checks</h3>
          <Table label="Checks" head={["When", "What", "Result"]} rows={model.history.map((r) => ({
            key: r.id, cells: [<span key="t" className="whitespace-nowrap">{time(r.ts)}</span>, r.kind === "drift" ? "Data" : "Quality", <State key="s" tone={r.breached ? "attention" : r.payload.skipped ? "off" : "good"}>{result(r)}</State>],
          }))} />
        </>
      )}
      <Outcomes id={model.id} />
    </Section>
  )
}

function Outcomes({ id }: { id: string }) {
  const upload = useUpload()
  const [problem, setProblem] = useState<Error | null>(null)
  return (
    <div className="grid max-w-prose gap-3">
      <Field label="Upload what really happened" hint="A CSV file with two columns, entity_id and the outcome. Only needed when the outcome is not in the source table.">
        {(field) => <input {...field} type="file" accept=".csv,text/csv" disabled={upload.isPending} onChange={async (e) => {
          const input = e.currentTarget
          const file = input.files?.[0]
          if (!file) return
          setProblem(null)
          upload.reset()
          try {
            upload.mutate({ id, rows: readOutcomes(await file.text()) })
          } catch (error) {
            setProblem(error as Error)
          }
          input.value = "" // so the same file can be chosen again
        }} />}
      </Field>
      <Problem error={problem ?? upload.error} />
      {upload.data && <Note>{number(upload.data.rows)} outcomes saved. The next check uses them.</Note>}
    </div>
  )
}
