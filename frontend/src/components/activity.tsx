import { useState } from "react"
import type { EventOut, RunOut } from "@/api-types"
import { Button, Raw, State, Table } from "@/components/ui"
import type { useRunEvents } from "@/lib/api"
import { money, number, plain, say } from "@/lib/words"

const SHOWN = 100

/** One line per event. Agents often call a tool without saying anything, which gives no line. */
export function describe(event: EventOut): { what: string; text: string; bad?: boolean } | null {
  const p = event.payload
  switch (event.kind) {
    case "thought_summary":
      return p.text ? { what: "Says", text: p.text } : null
    case "tool_call":
      return { what: "Uses", text: `${say(p.tool)}${Object.keys(p.args ?? {}).length ? ` (${Object.entries(p.args).map(([k, v]) => `${k.replaceAll("_", " ")}: ${plain(v)}`).join("; ")})` : ""}` }
    case "tool_result":
      return p.status === "ok" ? null : { what: "Gets", text: p.message || say(p.status), bad: p.status !== "needs_answer" && p.status !== "needs_approval" }
    case "handoff":
      return { what: "Hands over", text: p.summary ?? p.objective ?? p.rationale ?? p.reason ?? (p.findings?.length ? p.findings.map((f: any) => f.detail).join(" ") : "Its result") }
    case "error":
      return { what: "Fails", text: p.error, bad: true }
  }
}

export function Activity({ run, stream }: { run: RunOut; stream: ReturnType<typeof useRunEvents> }) {
  const [all, setAll] = useState(false)
  const lines = stream.events.flatMap((event) => {
    const line = describe(event)
    return line ? [{ event, ...line }] : []
  }).reverse()
  const total = run.usage.reduce((sum, u) => ({ tool_calls: sum.tool_calls + u.tool_calls, tokens_in: sum.tokens_in + u.tokens_in, tokens_out: sum.tokens_out + u.tokens_out, cost: sum.cost + u.cost }),
    { tool_calls: 0, tokens_in: 0, tokens_out: 0, cost: 0 })
  const cells = (u: typeof total) => [number(u.tool_calls), number(u.tokens_in), number(u.tokens_out), money(u.cost)]
  return (
    <div className="grid gap-8 [&>*]:min-w-0">
      {run.usage.length > 0 && (
        <Table label="Use per agent" numeric={[1, 2, 3, 4]} head={["Agent", "Tool calls", "Tokens read", "Tokens written", "Cost"]} rows={[
          ...run.usage.map((u) => ({ key: u.agent, cells: [say(u.agent), ...cells(u)] })),
          { key: "total", cells: [<strong key="t">Together</strong>, ...cells(total)] },
        ]} />
      )}
      <div className="grid gap-3">
        <div className="flex flex-wrap justify-between gap-3">
          <h2>What the agents did</h2>
          {stream.ended ? <State tone="off">The run has ended</State> : stream.live ? <State tone="busy">Live</State> : <State tone="waiting">Connecting…</State>}
        </div>
        {lines.length === 0 && <p className="text-soft">Nothing yet.</p>}
        <ol className="grid" aria-label="Events, newest first">
          {(all ? lines : lines.slice(0, SHOWN)).map(({ event, what, text, bad }) => (
            <li key={event.id} className="grid gap-x-6 border-b border-line py-2.5 sm:grid-cols-[5rem_10rem_6rem_minmax(0,1fr)]">
              <time dateTime={event.ts} className="text-soft tabular-nums">{new Date(event.ts).toLocaleTimeString("en-GB")}</time>
              <span className="font-semibold">{say(event.agent)}</span>
              <span className={bad ? "font-semibold text-signal" : "text-soft"}>{what}</span>
              <div className="min-w-0 break-words">
                {text}
                {event.kind === "handoff" && <Raw title="Full handover" value={event.payload} />}
              </div>
            </li>
          ))}
        </ol>
        {!all && lines.length > SHOWN && <Button className="w-fit" onClick={() => setAll(true)}>Show all {lines.length}</Button>}
      </div>
    </div>
  )
}
