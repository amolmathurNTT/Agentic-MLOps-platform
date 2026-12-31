import { Facts, Loaded, Page, Section, State, Table } from "@/components/ui"
import { usePlatform, useServices } from "@/lib/api"
import { money, percent, plain, say } from "@/lib/words"

const TIERS: Record<string, string> = {
  T0: "Always allowed", T1: "Asks once per connector", T2: "Allowed once you approved the plan", T3: "Asks every time, costs money",
  T4: "Asks every time, never available to agents",
}

export function Settings() {
  return (
    <Page title="Settings" intro="What the platform runs on and which limits it keeps. To change something, edit the files in the folder configs and restart the platform.">
      <Section title="Services">
        <Loaded from={useServices()}>
          {(services) => <Table label="Services" head={["Service", "State", "Detail"]} rows={services.map((s) => ({
            key: s.name, cells: [<span key="n" className="whitespace-nowrap">{s.name}</span>, <State key="s" tone={s.ok ? "good" : "attention"}>{s.ok ? "Running" : "Down"}</State>, s.ok ? "" : s.detail],
          }))} />}
        </Loaded>
      </Section>
      <Loaded from={usePlatform()}>
        {(p) => (
          <>
            <Section title="Platform">
              <Facts facts={[
                ["AWS", p.aws_mode === "emulator" ? "AWS Emulator on this machine" : "Your AWS account"],
                ["Language model", p.llm_provider === "fake" ? "Fake, with scripted answers. No calls to Bedrock and no costs" : `${say(p.llm_provider)}, ${p.llm_model}`],
                ["Limit per run", `${money(p.cost_limit)} and ${p.step_limit} tool calls. Then the run stops and asks you`],
                ["MLflow", <a key="m" href={p.mlflow_url} target="_blank" rel="noreferrer">{p.mlflow_url}</a>],
              ]} />
            </Section>
            <Section title="What agents may do">
              <Table label="Rules for tools" head={["Action", "Rule", "Agents"]} rows={p.tools.map((t) => ({ key: t.name, cells: [say(t.name), TIERS[t.tier] ?? t.tier, plain(t.agents.map(say)) || "None"] }))} />
            </Section>
            <Section title="Least that data must offer">
              <Facts facts={[
                ["Rows with a known outcome", p.data_requirements.min_rows], ["Rows for each outcome", p.data_requirements.min_rows_per_class],
                ["Rows without an outcome", `At most ${percent(p.data_requirements.max_missing_target)}`],
              ]} />
            </Section>
            <Section title="When to train again">
              <Facts facts={[
                ["Predictions needed for a check", p.monitoring.min_rows], ["Predictions compared", `The latest ${p.monitoring.window_rows}`],
                ["A column counts as changed", `Above ${p.monitoring.psi_limit} (population stability index)`], ["Accepted loss of quality", p.monitoring.max_metric_drop],
                ["Known outcomes needed", `${p.monitoring.min_known}, to measure quality`], ["Between two proposals", `${p.monitoring.quiet_days} days`],
                ["Outcomes", p.monitoring.outcomes_from_source ? "Read from the source table" : "Only the ones you upload"],
              ]} />
            </Section>
          </>
        )}
      </Loaded>
    </Page>
  )
}
