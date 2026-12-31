import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { approval, done, FakeEvents, graph, plan, platform, Refusal, run } from "./platform"

const connected = { id: "c1", category: "data_source", impl: "postgres", status: "connected", sampling_approved: false, checks: [{ permission: "connect", allowed: true, detail: "" }] }
const catalog = [{
  category: "data_source", impl: "postgres", required_permissions: ["connect"],
  config_schema: { required: ["host", "password"], properties: { host: { type: "string" }, port: { type: "integer", default: 5432 }, password: { type: "string", format: "password" }, sslmode: { enum: ["disable", "prefer"], default: "prefer" } } },
}]
const user = userEvent.setup()
const click = async (name: string | RegExp) => user.click(await screen.findByRole("button", { name }))

describe("a request", () => {
  it("starts a run and opens it", async () => {
    const { sent } = platform("/", { "GET /projects/p1/connectors": [connected], "POST /projects/p1/requests": { run_id: "r1" }, "GET /runs/r1": run() })
    await click("Predict which customers will churn")
    await click("Start")
    expect(await screen.findByRole("heading", { level: 1, name: "predict churn" })).toBeTruthy()
    expect(sent).toEqual([{ key: "POST /projects/p1/requests", body: { text: "Predict which customers will churn" } }])
  })
  it("cannot be sent without a data source", async () => {
    platform("/", {})
    await user.type(await screen.findByLabelText("Your request"), "x")
    expect(await screen.findByText(/No data source is connected/)).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Start" }).disabled).toBe(true)
  })
})

describe("a run", () => {
  it("shows live events once each, and reads the run again when it changes", async () => {
    const { answers } = platform("/runs/r1?show=activity", { "GET /runs/r1": run({ status: "discovering" }) })
    await screen.findByText("Looking at the data")
    const stream = FakeEvents.all.at(-1)!
    const event = (id: number, kind: string, payload: object) => ({ id, agent: "discovery", kind, payload, tokens_in: 0, tokens_out: 0, cost: 0, ts: "2026-12-30T10:00:00Z" })
    act(() => {
      stream.onopen?.()
      stream.send("agent", event(1, "tool_call", { tool: "profile", args: { table: "customers" } }))
      stream.send("agent", event(2, "error", { error: "<b>went wrong</b>" }))
      stream.send("agent", event(1, "tool_call", { tool: "profile", args: { table: "customers" } }))
      stream.send("agent", event(3, "thought_summary", { text: "" }))
    })
    expect(await screen.findByText("<b>went wrong</b>")).toBeTruthy() // as text, never as markup
    expect(screen.getAllByText("Profile (table: customers)")).toHaveLength(1)
    expect(within(screen.getByRole("list", { name: "Events, newest first" })).getAllByRole("listitem")).toHaveLength(2)
    expect(screen.getByText("Live")).toBeTruthy()

    answers["GET /runs/r1"] = run({ status: "completed", ended: true, ended_at: "2026-12-30T10:01:00Z", message: "Version 1 is in use. Example: POST x" })
    act(() => {
      stream.send("run")
      stream.send("end")
    })
    expect(await screen.findByText(/^Version 1 is in use\./)).toBeTruthy()
    expect(screen.queryByText(/POST x/)).toBeNull()
    expect(stream.closed).toBe(true)
    expect(screen.queryByRole("button", { name: "Cancel run" })).toBeNull()
  })

  it("asks before cancelling", async () => {
    const { sent } = platform("/runs/r1", { "GET /runs/r1": run(), "POST /runs/r1/cancel": undefined })
    await click("Cancel run")
    await click("Keep it as it is")
    expect(sent).toEqual([])
    await click("Cancel run")
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancel run" }))
    await waitFor(() => expect(sent.map((s) => s.key)).toEqual(["POST /runs/r1/cancel"]))
  })

  it("shows the details of the stage that is picked", async () => {
    platform("/runs/r1", { "GET /runs/r1": run({ plan, stages: [done("clarify"), done("train", { best_trial: "linear-2", reason: "Simple" })] }) })
    expect(await screen.findByText("linear-2")).toBeTruthy() // the last one that was finished
    await click(/^Set test data aside/)
    expect(await screen.findByText("Test share: 0.2")).toBeTruthy()
  })

  it("tells when the worker is not running", async () => {
    platform("/runs/r1", { "GET /runs/r1": run({ status: "queued" }), "GET /platform/services": [{ name: "Worker", ok: false, detail: "Start it" }, { name: "MLflow", ok: false, detail: "Other" }] })
    expect((await screen.findByRole("alert")).textContent).toBe("Worker: Start it.")
  })

  it("sends an answer to a question", async () => {
    const question = { id: "q1", run_id: "r1", request: "predict churn", agent: "supervisor", text: "Which table?", asked_at: "2026-12-30T10:00:00Z", answer: null, answered_by: null, answered_at: null }
    const { sent } = platform("/runs/r1", { "GET /runs/r1": run({ status: "awaiting_answer", questions: [question] }), "POST /questions/q1/answer": undefined })
    await user.type(await screen.findByLabelText("Which table?"), " customers ")
    await click("Send answer")
    await waitFor(() => expect(sent).toEqual([{ key: "POST /questions/q1/answer", body: { text: "customers" } }]))
  })
})

describe("approvals", () => {
  const show = (kind: string, payload: Record<string, unknown>, answer: unknown = undefined) =>
    platform("/approvals", { "GET /approvals?status=pending": [approval(kind, payload)], [`POST /approvals/a-${kind}/decision`]: answer })

  it("shows the plan, and can approve it or ask for changes", async () => {
    const { sent } = show("plan", { version: 1, graph })
    expect(await screen.findByText("cancel_date")).toBeTruthy()
    expect(screen.getByText("Asks you again.")).toBeTruthy()
    await user.type(screen.getByLabelText("Or ask for a different plan"), "Simpler")
    await click("Ask for changes")
    await click("Approve plan")
    await waitFor(() => expect(sent.map((s) => s.body)).toEqual([{ approve: false, comment: "Simpler" }, { approve: true, comment: "" }]))
  })
  it("does not offer changes after the last version", async () => {
    show("plan", { version: 5, graph })
    await screen.findByText("cancel_date")
    expect(screen.queryByLabelText("Or ask for a different plan")).toBeNull()
  })
  it("shows a new model next to guessing, and asks twice before refusing", async () => {
    const scores = { candidate: { f1: 0.5, average_precision: 0.655 }, baseline: { f1: 0.4, average_precision: 0.25 } }
    const { sent } = show("deploy", { args: { model: "m", version: 2, replaces_version: 1, summary: "Good.", metric: "average_precision", scores, test_rows: 1000, most_useful_columns: [{ column: "usage" }] } })
    const table = await screen.findByRole("region", { name: "Results on the test data" })
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["", "Average precision", "F1"])
    expect(within(table).getByText("0.655")).toBeTruthy()
    await click("Do not use it")
    expect(sent).toEqual([])
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Do not use it" }))
    await waitFor(() => expect(sent[0].body).toEqual({ approve: false, comment: "" }))
  })
  it("shows why an answer was not accepted", async () => {
    show("budget", { cost_used: "5.1", cost_limit: "5", steps_used: 9, step_limit: 200, new_cost_limit: "10.1", new_step_limit: 200 }, new Refusal(409, "This was already approved."))
    expect(await screen.findByText("$10.10 and 200 tool calls")).toBeTruthy()
    await click("Raise the limit and continue")
    expect((await screen.findByRole("alert")).textContent).toBe("This was already approved.")
  })
  it.each([
    ["start_retrain", { args: { model: "m", version: 1, advice: { summary: "Customers changed." }, report: { drift: { columns: [{ column: "plan", drifted: true }], drift_share: 0.5, limit: 0.3 }, quality: null } } }, "50%, accepted up to 30%", "Train again"],
    ["sampling", { connector: "postgres", notice: "Rows go to the LLM." }, "Rows go to the LLM.", "Allow reading rows"],
    ["stage_failed", { stage: "train", error: "Out of memory", attempts: 3 }, "Out of memory", "Try again"],
    ["worker_error", { error: "Broken" }, "Broken", "Try again"],
    ["something_new", { args: { reason: "New" } }, "New", "Approve"],
  ])("explains %s", async (kind, payload, text, button) => {
    show(kind, payload)
    expect(await screen.findByText(text)).toBeTruthy()
    expect(screen.getByRole("button", { name: button })).toBeTruthy()
  })
})

describe("connectors", () => {
  it("makes the form from the catalog, and says why a login does not work", async () => {
    const failed = { ...connected, status: "failed", checks: [{ permission: "connect", allowed: false, detail: "wrong password" }] }
    const { sent } = platform("/connectors", { "GET /connectors/catalog": catalog, "POST /projects/p1/connectors": failed })
    await user.type(await screen.findByLabelText("Host"), "db")
    const password = screen.getByLabelText<HTMLInputElement>("Password")
    expect(password.type).toBe("password")
    await user.type(password, " s3cret ")
    await click("Connect and check")
    expect((await screen.findByRole("alert")).textContent).toContain("wrong password")
    expect(sent[0].body).toEqual({ impl: "postgres", config: { host: "db", port: 5432, password: " s3cret ", sslmode: "prefer" } })
  })
  it("changes the login of an existing one", async () => {
    const { sent } = platform("/connectors", { "GET /projects/p1/connectors": [connected], "GET /connectors/catalog": catalog, "PUT /connectors/c1": connected })
    await click("Change the login")
    await user.type(screen.getByLabelText("Host"), "db")
    await user.type(screen.getByLabelText("Password"), "x")
    await click("Save and check")
    await waitFor(() => expect(screen.queryByLabelText("Host")).toBeNull())
    expect(sent[0].key).toBe("PUT /connectors/c1")
  })
})

describe("models and monitoring", () => {
  const model = { id: "m2", run_id: "r1", model: "m", version: 2, status: "champion", problem: "binary_classification", target: "churned", metric: "f1", metrics: { f1: 0.5 }, labels: ["0", "1"], features: ["a"], approved_by: "user:amy", created_at: "2026-12-30T10:00:00Z", deployed_at: "2026-12-30T10:00:00Z", can_roll_back: true, example_url: "http://x/predict/m", example_body: { rows: [] } }

  it("goes back only after a second click", async () => {
    const { sent } = platform("/models", { "GET /projects/p1/models": [model], "POST /models/m2/rollback": { model: "m", version: 1, warning: null } })
    await click("Go back to the version before")
    expect(sent).toEqual([])
    await click("Go back")
    expect(await screen.findByText(/Version 1 is in use again/)).toBeTruthy()
    expect(sent.map((s) => s.key)).toEqual(["POST /models/m2/rollback"])
  })

  const watched = {
    id: "m2", model: "m", version: 2, metric: "f1", deployed_at: null, check_every_hours: 24, drift_share_limit: 0.3, performance: null, outcomes: 0, alarms: null,
    drift: { id: "d1", kind: "drift", breached: true, ts: "2026-12-30T10:00:00Z", payload: { rows: 300, drift_share: 0.5, limit: 0.3, columns: [{ column: "age", psi: 0.01, drifted: false }, { column: "plan", psi: 0.4, drifted: true }] } },
    history: [], service: [{ start: "2026-12-30T10:00:00Z", predictions: 5, latency_ms: 12, latency_p95_ms: 30, errors: null }],
  }
  const monitored = { "GET /projects/p1/monitoring?days=1": [watched], "GET /platform": { monitoring: { psi_limit: 0.2 } } }

  it("shows what changed, and says when AWS cannot be reached", async () => {
    platform("/monitoring", monitored)
    const bars = within(await screen.findByRole("figure", { name: "Change per column" })).getAllByRole("listitem")
    expect(bars.map((b) => b.textContent)).toEqual(["planChanged0.40", "age0.01"])
    expect(screen.getByText("AWS cannot be reached")).toBeTruthy()
  })
  it("checks now, and waits for the new report", async () => {
    const { sent, answers } = platform("/monitoring", { ...monitored, "POST /models/m2/drift-checks": () => { answers["GET /projects/p1/monitoring?days=1"] = [{ ...watched, history: [watched.drift] }]; return undefined } })
    await click("Check now")
    await waitFor(() => expect(sent[0].key).toBe("POST /models/m2/drift-checks"))
    expect(await screen.findByRole("button", { name: "Check now" })).toBeTruthy()
  })
  it("uploads outcomes, and explains a file that does not fit", async () => {
    const { sent } = platform("/monitoring", { ...monitored, "POST /models/m2/ground-truth": { rows: 1 } })
    const input = await screen.findByLabelText("Upload what really happened")
    await user.upload(input, new File(["1,2,3"], "a.csv", { type: "text/csv" }))
    expect((await screen.findByRole("alert")).textContent).toContain("Line 1")
    await user.upload(input, new File(["7,1"], "b.csv", { type: "text/csv" }))
    expect(await screen.findByText(/1 outcomes saved/)).toBeTruthy()
    expect(sent[0].body).toEqual({ rows: [{ entity_id: "7", actual: "1" }] })
    expect(screen.queryByRole("alert")).toBeNull()
  })
})

it("keeps showing the page when the platform stops answering", async () => {
  platform("/questions", { "GET /questions": new Refusal(503, "The platform database cannot be reached.") })
  expect((await screen.findByRole("alert")).textContent).toBe("The platform database cannot be reached.")
})

it("keeps the menu when a page breaks", async () => {
  const quiet = vi.spyOn(console, "error").mockImplementation(() => {})
  platform("/connectors", { "GET /connectors/catalog": [{ ...catalog[0], config_schema: null }] })
  expect((await screen.findByRole("alert")).textContent).toContain("could not be shown")
  await user.click(screen.getByRole("link", { name: "Runs" }))
  expect(await screen.findByLabelText("Your request")).toBeTruthy()
  quiet.mockRestore()
})
