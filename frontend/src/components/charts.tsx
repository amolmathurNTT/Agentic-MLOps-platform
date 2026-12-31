/** Small charts with one series each: black for the data, red only for what passed a limit. */
import { useState } from "react"
import { State } from "@/components/ui"

/** A round number at or above the largest value. */
export function top(values: number[]) {
  const most = Math.max(...values, 0)
  if (most === 0) return 1
  const size = 10 ** Math.floor(Math.log10(most))
  return [1, 2, 2.5, 5, 10].map((n) => n * size).find((n) => n >= most)!
}

export interface Bar {
  key: string
  value: number
  over: boolean
}

export function LimitBars({ bars, limit, limitName, format, overWord, label }: { bars: Bar[]; limit: number; limitName: string; format: (value: number) => string; overWord: string; label: string }) {
  const max = Math.max(top(bars.map((b) => b.value)), limit * 1.25)
  return (
    <figure className="grid gap-2" aria-label={label}>
      <ul className="grid">
        {bars.map((bar) => (
          <li key={bar.key} className="grid items-center gap-x-6 gap-y-1 py-1.5 sm:grid-cols-[12rem_minmax(0,1fr)]">
            <span className="flex flex-wrap justify-between gap-x-3 break-words">{bar.key}{bar.over && <State tone="attention">{overWord}</State>}</span>
            <span className="relative flex h-8 items-center gap-2 pr-16">
              <span className={`h-4 min-w-0.5 rounded-r-sm ${bar.over ? "bg-signal" : "bg-ink"}`} style={{ width: `${(bar.value / max) * 100}%` }} />
              <span aria-hidden className="absolute inset-y-0 border-l-[1.5px] border-dashed border-soft" style={{ left: `calc((100% - 4rem) * ${limit / max})` }} />
              <span className="absolute bg-page px-1 text-[0.9375rem] leading-tight tabular-nums" style={{ left: `calc((100% - 4rem) * ${bar.value / max} + 0.25rem)` }}>{format(bar.value)}</span>
            </span>
          </li>
        ))}
      </ul>
      <figcaption className="text-[0.9375rem] text-soft">Dashed line: {limitName}, {format(limit)}</figcaption>
    </figure>
  )
}

export interface Point {
  start: string
  value: number | null
  /** Shown with the value when pointing at it. */
  more?: string
}

const W = 600
const H = 120

export function Columns({ title, points, format, when, alarming = false }: { title: string; points: Point[]; format: (value: number) => string; when: (start: string) => string; alarming?: boolean }) {
  const [at, setAt] = useState<number | null>(null)
  const max = top(points.map((p) => p.value ?? 0))
  const slot = W / points.length
  const width = Math.min(24, slot - 2)
  const shown = at === null ? null : points[at]
  const move = (step: number) => setAt((old) => Math.min(points.length - 1, Math.max(0, (old ?? (step > 0 ? -1 : points.length)) + step)))
  return (
    <figure className="grid content-start gap-2">
      <figcaption className="grid">
        <span className="font-semibold">{title}</span>
        <span className="min-h-6 text-[0.9375rem] text-soft" aria-live="polite">
          {shown ? `${when(shown.start)}: ${shown.value === null ? "no data" : format(shown.value)}${shown.more ? `, ${shown.more}` : ""}` : `Highest on the scale: ${format(max)}`}
        </span>
      </figcaption>
      <svg
        viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-28 w-full" role="img" tabIndex={0}
        aria-label={`${title}. Use the arrow keys to read the values.`}
        onKeyDown={(e) => { if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); move(e.key === "ArrowRight" ? 1 : -1) } }}
        onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)}
      >
        {[0, H / 2].map((y) => <line key={y} x1={0} x2={W} y1={y + 0.5} y2={y + 0.5} stroke="var(--line)" vectorEffect="non-scaling-stroke" />)}
        <line x1={0} x2={W} y1={H - 0.5} y2={H - 0.5} stroke="var(--soft)" vectorEffect="non-scaling-stroke" />
        {points.map((point, i) => {
          const height = Math.max(point.value ? 2 : 0, ((point.value ?? 0) / max) * (H - 2))
          return (
            <g key={point.start} onPointerEnter={() => setAt(i)}>
              <rect x={i * slot} y={0} width={slot} height={H} fill={at === i ? "var(--panel)" : "transparent"} />
              {height > 0 && <rect x={i * slot + (slot - width) / 2} y={H - height} width={width} height={height} rx={1.5} fill={alarming ? "var(--signal)" : "var(--ink)"} />}
            </g>
          )
        })}
      </svg>
      <div className="flex justify-between text-sm text-soft" aria-hidden><span>{when(points[0].start)}</span><span>{when(points[points.length - 1].start)}</span></div>
    </figure>
  )
}
