import { Link } from "react-router"
import type { ModelOut } from "@/api-types"
import { Button, Confirm, Copyable, Facts, Loaded, Note, Page, Problem, Section, State, Table } from "@/components/ui"
import { useModels, useRollback, useServices } from "@/lib/api"
import { person, say, score, time } from "@/lib/words"

export function Models() {
  return (
    <Page title="Models" intro="Every stored version. The version in use answers predictions. You can go back to the one before it at any time.">
      <Loaded from={useModels()} empty="No model has been stored yet.">
        {(models) => <>{Object.entries(Object.groupBy(models, (m) => m.model)).map(([name, versions]) => <Model key={name} name={name} versions={versions!} />)}</>}
      </Loaded>
    </Page>
  )
}

function Model({ name, versions }: { name: string; versions: ModelOut[] }) {
  const rollback = useRollback()
  const api = useServices().data?.find((s) => s.name === "Prediction API")
  const used = versions.find((v) => v.status === "champion")
  const { metric } = versions[0]
  return (
    <Section title={name} aside={used?.can_roll_back && (
      <Confirm trigger={<Button busy={rollback.isPending}>Go back to the version before</Button>} title={`Stop using version ${used.version}?`} action="Go back"
        text="The version that was in use before answers all predictions from then on. Version numbers and stored models stay as they are." onConfirm={() => rollback.mutate(used.id)} />
    )}>
      <Problem error={rollback.error} />
      {rollback.data && <Note>Version {rollback.data.version} is in use again. {rollback.data.warning}</Note>}
      <Table label={`Versions of ${name}`} numeric={[2]} head={["Version", "State", say(metric), "Put into use", "Approved by", "Run"]} rows={versions.map((v) => ({
        key: v.id,
        cells: [
          v.version, <State key="s" tone={v.status === "champion" ? "good" : "off"}>{say(v.status)}</State>, v.metrics[metric] === undefined ? "" : score(v.metrics[metric]),
          v.deployed_at ? time(v.deployed_at) : "Never", person(v.approved_by), v.run_id && <Link key="r" to={`/runs/${v.run_id}`}>Open</Link>,
        ],
      }))} />
      {used && (
        <>
          <h3>Ask it for predictions</h3>
          <Facts facts={[
            ["Address", <code key="a" className="text-[0.9375rem]">POST {used.example_url}</code>],
            ["Prediction API", api && <State key="p" tone={api.ok ? "good" : "attention"}>{api.detail}</State>],
            ["Predicts", `${used.target}: ${used.labels.length ? used.labels.join(" or ") : "a number"}`],
          ]} />
          <Copyable label="Example body" text={JSON.stringify(used.example_body, null, 2)} />
        </>
      )}
    </Section>
  )
}
