import { Database } from "lucide-react"
import { useState } from "react"
import type { CatalogOut, ConnectorOut } from "@/api-types"
import { Button, Field, Loaded, Page, Problem, Section, State, Table } from "@/components/ui"
import { useCatalog, useConnect, useConnectors, useProbe } from "@/lib/api"
import { say } from "@/lib/words"

export function Connectors() {
  const connectors = useConnectors()
  const catalog = useCatalog()
  return (
    <Page title="Connectors" intro="Where your data comes from. Logins are kept in AWS Secrets Manager and are never shown again. The platform only ever reads.">
      <Loaded from={connectors}>
        {(list) => (
          <Loaded from={catalog}>
            {(all) => (
              <>
                {list.map((c) => <Connected key={c.id} connector={c} entry={all.find((e) => e.impl === c.impl)} />)}
                {all.filter((e) => !list.some((c) => c.category === e.category)).map((e) => (
                  <Section key={e.impl} title={`Connect ${say(e.impl)}`} aside={<Kind category={e.category} />}><Login entry={e} /></Section>
                ))}
              </>
            )}
          </Loaded>
        )}
      </Loaded>
    </Page>
  )
}

const Kind = ({ category }: { category: string }) => <span className="inline-flex items-center gap-2 text-soft"><Database className="size-4" aria-hidden />{say(category)}</span>

function Connected({ connector, entry }: { connector: ConnectorOut; entry?: CatalogOut }) {
  const probe = useProbe()
  const [editing, setEditing] = useState(connector.status !== "connected")
  return (
    <Section title={say(connector.impl)} aside={<Kind category={connector.category} />}>
      <p className="flex flex-wrap gap-x-6 gap-y-1">
        <State tone={connector.status === "connected" ? "good" : "attention"}>{connector.status === "failed" ? "Cannot be used" : say(connector.status)}</State>
        <span className="text-soft">{connector.sampling_approved ? "Agents may read a few real rows, as you approved" : "Agents see statistics only, no real rows"}</span>
      </p>
      {connector.checks.length > 0 && (
        <Table label="What the login may do" head={["Permission", "Result", "Detail"]} rows={connector.checks.map((c) => {
          const needed = entry?.required_permissions.includes(c.permission) ?? true
          return { key: c.permission, cells: [say(c.permission), <State key="s" tone={c.allowed ? "good" : needed ? "attention" : "off"}>{c.allowed ? "Yes" : needed ? "No" : "No, but not required"}</State>, c.detail] }
        })} />
      )}
      <Problem error={probe.error} />
      <div className="flex flex-wrap gap-3">
        <Button busy={probe.isPending} onClick={() => probe.mutate(connector.id)}>Check again</Button>
        {!editing && <Button onClick={() => setEditing(true)}>Change the login</Button>}
      </div>
      {editing && entry && <Login entry={entry} id={connector.id} onDone={() => setEditing(false)} />}
    </Section>
  )
}

interface FieldRule {
  title?: string
  type?: string
  enum?: string[]
  default?: string | number
  format?: string
}

/** The form is made from what the connector says it needs, so a new connector needs no work here. */
function Login({ entry, id, onDone }: { entry: CatalogOut; id?: string; onDone?: () => void }) {
  const connect = useConnect()
  const fields = Object.entries(entry.config_schema.properties as Record<string, FieldRule>)
  const required: string[] = entry.config_schema.required ?? []
  return (
    <form className="grid max-w-3xl gap-4 sm:grid-cols-2" autoComplete="off" onSubmit={(e) => {
      e.preventDefault()
      const form = new FormData(e.currentTarget)
      const config: Record<string, unknown> = {}
      for (const [name, rule] of fields) {
        const value = String(form.get(name) ?? "")
        if (value !== "") config[name] = rule.type === "integer" || rule.type === "number" ? Number(value) : value
      }
      connect.mutate({ id, impl: entry.impl, config }, { onSuccess: (saved) => { if (saved.status === "connected") onDone?.() } })
    }}>
      {fields.map(([name, rule]) => (
        <Field key={name} label={name === "sslmode" ? "Encryption (sslmode)" : say(name)}>
          {(field) => rule.enum
            ? <select {...field} name={name} defaultValue={rule.default}>{rule.enum.map((option) => <option key={option}>{option}</option>)}</select>
            : <input {...field} name={name} defaultValue={rule.default} required={required.includes(name)} spellCheck={false}
                type={rule.format === "password" ? "password" : rule.type === "integer" ? "number" : "text"} autoComplete={rule.format === "password" ? "new-password" : "off"} />}
        </Field>
      ))}
      <div className="grid gap-4 sm:col-span-2">
        <Problem error={connect.error} />
        {connect.data && connect.data.status !== "connected" && <Problem error={new Error(`This login does not work: ${connect.data.checks.filter((c) => !c.allowed).map((c) => `${say(c.permission)}. ${c.detail}`).join(" ")}`)} />}
        <div className="flex flex-wrap gap-3">
          <Button type="submit" look="main" busy={connect.isPending}>{id ? "Save and check" : "Connect and check"}</Button>
          {onDone && <Button onClick={onDone}>Close</Button>}
        </div>
      </div>
    </form>
  )
}
