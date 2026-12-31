import { useState } from "react"
import { Link } from "react-router"
import type { ExperimentOut, TrialOut } from "@/api-types"
import { Scores, settingsText } from "@/components/approval"
import { Field, Loaded, Page, Section, State, Table } from "@/components/ui"
import { useExperiments } from "@/lib/api"
import { say, score, smallerIsBetter, time } from "@/lib/words"

const mean = (trial: TrialOut, metric: string): number | undefined => trial.scores[metric]?.mean

export function sorted(trials: TrialOut[], metric: string) {
  const direction = smallerIsBetter(metric) ? 1 : -1
  return trials.toSorted((a, b) => {
    const [x, y] = [mean(a, metric), mean(b, metric)]
    return x === undefined ? 1 : y === undefined ? -1 : (x - y) * direction
  })
}

export function Experiments() {
  return (
    <Page title="Experiments" intro="Every model that was tried. The scores come from the training data, in rounds in which the model did not see the rows it was scored on.">
      <Loaded from={useExperiments()} empty="No models have been trained yet. They appear here once you approve a plan.">
        {(experiments) => <>{experiments.map((e) => <Experiment key={e.run_id} experiment={e} />)}</>}
      </Loaded>
    </Page>
  )
}

function Experiment({ experiment }: { experiment: ExperimentOut }) {
  const metrics = Object.keys(experiment.trials[0]?.scores ?? {})
  const [metric, setMetric] = useState(experiment.metric || metrics[0])
  return (
    <Section title={experiment.request} aside={<Link to={`/runs/${experiment.run_id}`}>{experiment.trigger === "retrain" ? "Trained again" : "Run"} on {time(experiment.created_at)}</Link>}>
      <div className="max-w-xs">
        <Field label="Sort by">
          {(field) => <select {...field} value={metric} onChange={(e) => setMetric(e.target.value)}>{metrics.map((m) => <option key={m} value={m}>{say(m)}{m === experiment.metric ? " (goal)" : ""}</option>)}</select>}
        </Field>
      </div>
      <Table label={`Trials of ${experiment.request}`} numeric={[2]} head={["Trial", "Algorithm", say(metric), "Settings", "In MLflow"]} rows={sorted(experiment.trials, metric).map((t) => ({
        key: t.name,
        cells: [
          <span key="n" className="whitespace-nowrap">{t.name}{t.chosen && <span className="ml-3"><State tone="good">Chosen</State></span>}</span>, say(t.algorithm),
          <span key="s" className="whitespace-nowrap">{mean(t, metric) === undefined ? "" : <><strong>{score(mean(t, metric)!)}</strong> <span className="text-soft">± {score(t.scores[metric].spread)}</span></>}</span>,
          settingsText(t.params) || "Standard", <a key="m" href={t.mlflow_url} target="_blank" rel="noreferrer">Open</a>,
        ],
      }))} />
      {experiment.test_scores && <><h3>The chosen model on the test data</h3><Scores scores={experiment.test_scores} metric={experiment.metric} /></>}
    </Section>
  )
}
