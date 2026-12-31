/** Basic parts, in the way of shadcn/ui: our own small copies, on top of Radix where behaviour is hard to get right. */
import { AlertTriangle, Check, Circle, CircleDashed, Copy, Loader2, Minus, X } from "lucide-react"
import { AlertDialog, Tabs as RadixTabs } from "radix-ui"
import { type ComponentProps, type ReactNode, useEffect, useId, useState } from "react"
import type { ApiError } from "@/lib/api"

type Look = "main" | "plain" | "danger"

const looks: Record<Look, string> = {
  main: "bg-ink text-page border-ink hover:opacity-85",
  plain: "border-ink hover:bg-panel",
  danger: "bg-signal text-on-signal border-signal hover:opacity-85",
}

export function Button({ look = "plain", busy = false, children, className = "", ...rest }: ComponentProps<"button"> & { look?: Look; busy?: boolean }) {
  return (
    <button
      type="button" {...rest} disabled={busy || rest.disabled} aria-busy={busy}
      className={`inline-flex min-h-11 items-center justify-center gap-2 border-2 px-4 py-2 font-semibold disabled:opacity-50 ${looks[look]} ${className}`}
    >
      {busy && <Loader2 className="size-4 animate-spin" aria-hidden />}
      {children}
    </button>
  )
}

const box = "w-full border-2 border-ink bg-page px-3 py-2 min-h-11 placeholder:text-soft"

export function Field({ label, hint, children }: { label: string; hint?: string; children: (props: { id: string; className: string; "aria-describedby"?: string }) => ReactNode }) {
  const id = useId()
  return (
    <div className="grid gap-1.5">
      <label htmlFor={id} className="font-semibold">{label}</label>
      {children({ id, className: box, "aria-describedby": hint ? `${id}-hint` : undefined })}
      {hint && <p id={`${id}-hint`} className="text-[0.9375rem] text-soft">{hint}</p>}
    </div>
  )
}

/** Asks before doing something that cannot be undone with one click. */
export function Confirm({ trigger, title, text, action, onConfirm }: { trigger: ReactNode; title: string; text: string; action: string; onConfirm: () => void }) {
  return (
    <AlertDialog.Root>
      <AlertDialog.Trigger asChild>{trigger}</AlertDialog.Trigger>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <AlertDialog.Content className="fixed top-1/2 left-1/2 z-50 grid w-[min(32rem,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 gap-4 border-2 border-ink bg-page p-6">
          <AlertDialog.Title>{title}</AlertDialog.Title>
          <AlertDialog.Description>{text}</AlertDialog.Description>
          <div className="flex flex-wrap justify-end gap-3">
            <AlertDialog.Cancel asChild><Button>Keep it as it is</Button></AlertDialog.Cancel>
            <AlertDialog.Action asChild><Button look="danger" onClick={onConfirm}>{action}</Button></AlertDialog.Action>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  )
}

export function Tabs({ tabs, value, onChange }: { tabs: { key: string; label: string; content: ReactNode }[]; value: string; onChange: (key: string) => void }) {
  return (
    <RadixTabs.Root value={value} onValueChange={onChange}>
      <RadixTabs.List className="flex gap-6 overflow-x-auto border-b-2 border-ink">
        {tabs.map((tab) => (
          <RadixTabs.Trigger
            key={tab.key} value={tab.key}
            className="min-h-11 border-b-4 border-transparent font-semibold whitespace-nowrap text-soft -outline-offset-2 data-[state=active]:border-ink data-[state=active]:text-ink"
          >
            {tab.label}
          </RadixTabs.Trigger>
        ))}
      </RadixTabs.List>
      {tabs.map((tab) => <RadixTabs.Content key={tab.key} value={tab.key} className="pt-6">{tab.content}</RadixTabs.Content>)}
    </RadixTabs.Root>
  )
}

export type Tone = "good" | "busy" | "attention" | "waiting" | "off"
const signs = { good: Check, busy: Circle, attention: AlertTriangle, waiting: CircleDashed, off: Minus }

/** A state is always a sign and a word, never only a colour. */
export function State({ tone, children }: { tone: Tone; children: ReactNode }) {
  const Sign = signs[tone]
  return (
    <span className={`inline-flex items-start gap-1.5 align-top ${tone === "attention" ? "font-semibold text-signal" : tone === "good" || tone === "busy" ? "" : "text-soft"}`}>
      <Sign className={`mt-[0.25em] size-4 shrink-0 ${tone === "busy" ? "running-dot fill-current" : ""}`} aria-hidden />
      {children}
    </span>
  )
}

export function Problem({ error }: { error: ApiError | Error | null | undefined }) {
  if (!error) return null
  return (
    <p role="alert" className="flex items-start gap-2 border-l-4 border-signal bg-panel px-4 py-3">
      <X className="mt-1 size-4 shrink-0 text-signal" aria-hidden />
      <span className="min-w-0 break-words">{error.message}</span>
    </p>
  )
}

export const Note = ({ children }: { children: ReactNode }) => <p role="status" className="border-l-4 border-ink bg-panel px-4 py-3">{children}</p>

/** Shows an error, a word while loading, a hint when there is nothing, or the content. */
export function Loaded<T>({ from, empty, children }: { from: { data: T | undefined; error: Error | null; isPending: boolean }; empty?: ReactNode; children: (data: T) => ReactNode }) {
  if (from.data === undefined) return from.error ? <Problem error={from.error} /> : <p className="text-soft">Loading…</p>
  const nothing = Array.isArray(from.data) && from.data.length === 0
  return (
    <>
      {from.error && <Problem error={new Error(`This may be out of date. ${from.error.message}`)} />}
      {nothing && empty ? <div className="max-w-prose text-soft">{empty}</div> : children(from.data)}
    </>
  )
}

export function Page({ title, intro, actions, children }: { title: string; intro?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  useEffect(() => {
    document.title = `${title} · Agentic MLOps`
  }, [title])
  return (
    <div className="grid gap-8 [&>*]:min-w-0">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="grid min-w-0 gap-2">
          <h1 className="break-words">{title}</h1>
          {intro && <div className="max-w-prose text-soft">{intro}</div>}
        </div>
        {actions}
      </header>
      {children}
    </div>
  )
}

export const Section = ({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) => (
  <section className="grid gap-4 border-t-2 border-ink pt-4 [&>*]:min-w-0">
    <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2"><h2>{title}</h2>{aside}</div>
    {children}
  </section>
)

/** Scrolls sideways by itself when the screen is too narrow, so the page never does. */
export function Table({ head, rows, label, numeric = [] }: { head: string[]; rows: { key: string; cells: ReactNode[] }[]; label: string; numeric?: number[] }) {
  const align = (i: number) => (numeric.includes(i) ? "text-right tabular-nums" : "")
  return (
    <div className="overflow-x-auto" role="region" aria-label={label} tabIndex={0}>
      <table className="w-full border-collapse">
        <thead>
          <tr className="border-b-2 border-ink">{head.map((name, i) => <th key={name} scope="col" className={`py-2 pr-6 whitespace-nowrap last:pr-0 ${align(i)}`}>{name}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key} className="border-b border-line align-top">{row.cells.map((cell, i) => <td key={i} className={`py-2.5 pr-6 last:pr-0 ${align(i)}`}>{cell}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Facts({ facts }: { facts: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-8 gap-y-2 sm:grid-cols-[max-content_1fr]">
      {facts.filter(([, value]) => value !== null && value !== undefined && value !== "").map(([name, value]) => (
        <div key={name} className="contents"><dt className="text-soft max-sm:mt-2">{name}</dt><dd className="min-w-0 break-words">{value}</dd></div>
      ))}
    </dl>
  )
}

export function Raw({ title, value }: { title: string; value: unknown }) {
  return (
    <details>
      <summary className="flex min-h-11 w-fit cursor-pointer items-center underline underline-offset-4">{title}</summary>
      <pre className="max-h-96 overflow-auto bg-panel p-4 text-sm" tabIndex={0}>{JSON.stringify(value, null, 2)}</pre>
    </details>
  )
}

export function Copyable({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setCopied(false), 2000)
    return () => clearTimeout(timer)
  }, [copied])
  return (
    <div className="grid gap-2">
      <pre className="overflow-x-auto bg-panel p-4 text-sm" tabIndex={0} aria-label={label}>{text}</pre>
      <Button className="w-fit" onClick={() => void navigator.clipboard.writeText(text).then(() => setCopied(true))}>
        {copied ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}{copied ? "Copied" : `Copy ${label.toLowerCase()}`}
      </Button>
    </div>
  )
}
