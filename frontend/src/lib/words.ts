import type { RunSummary } from "@/api-types"

/** Technical names in the words of the user. An unknown name is shown as it is, without underscores. */
const words: Record<string, string> = {
  // status of a run
  queued: "Waiting to start", clarifying: "Clarifying the goal", discovering: "Looking at the data",
  awaiting_plan_approval: "Needs your approval", awaiting_approval: "Needs your approval", awaiting_answer: "Needs your answer",
  running: "Running", insufficient_data: "Data not good enough", failed: "Failed", halted: "Stopped, needs you", cancelled: "Cancelled",
  completed: "Finished",
  // stages
  clarify: "Clarify the goal", discover: "Look at the data", check_data: "Check that the data is enough", plan: "Write the plan",
  propose: "Look into the change", snapshot: "Save the data", validate: "Check the data", split: "Set test data aside",
  features: "Prepare columns", train: "Train models", measure: "Measure", evaluate: "Evaluate", register: "Store the model",
  deploy: "Put into use", monitor_setup: "Watch the model",
  // agents
  supervisor: "Supervisor", discovery: "Discovery agent", training: "Training agent", evaluation: "Evaluation agent", platform: "Platform",
  // measures
  average_precision: "Average precision", roc_auc: "ROC AUC", f1: "F1", recall: "Recall", precision: "Precision", accuracy: "Accuracy",
  mae: "Mean absolute error", rmse: "Root mean squared error", r2: "R²",
  // algorithms
  linear: "Linear", random_forest: "Random forest", gradient_boosting: "Gradient boosting",
  // models
  candidate: "Stored", champion: "In use", archived: "Replaced",
  // connectors
  connected: "Connected", needs_reconnect: "Needs its login again", postgres: "PostgreSQL", data_source: "Data source",
  connect: "Connect", list_tables: "List tables", read_columns: "Read columns", read_rows: "Read rows",
  read_only_login: "Login can only read",
  // kinds of prediction
  binary_classification: "Yes or no", multiclass_classification: "One of several outcomes", regression: "A number",
}

export const say = (name: string) => words[name] ?? sentence(name.replaceAll("_", " "))
export const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)
export const person = (name: string | null) => name?.replace(/^user:/, "") ?? ""

export const needsUser = (status: RunSummary["status"]) =>
  ["awaiting_plan_approval", "awaiting_approval", "awaiting_answer", "halted"].includes(status)

/** For these, a smaller value is better. */
export const smallerIsBetter = (metric: string) => metric === "mae" || metric === "rmse"

export const number = (value: number) => new Intl.NumberFormat("en", { maximumFractionDigits: 2 }).format(value)
export const score = (value: number) => (Math.abs(value) >= 100 ? number(value) : value.toFixed(3))
export const percent = (value: number) => `${Math.round(value * 100)}%`
export const money = (value: number) => `$${value.toFixed(2)}`
export const milliseconds = (value: number) => value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${value < 10 ? value.toFixed(1) : Math.round(value)} ms`

export const time = (value: string) => new Date(value).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })

export function duration(from: string, to: string | null, now = Date.now()) {
  const seconds = Math.max(0, Math.round(((to ? Date.parse(to) : now) - Date.parse(from)) / 1000))
  if (seconds < 60) return `${seconds} s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`
  return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`
}

/** A value from a plan or a tool call, on one line. */
export const plain = (value: unknown): string =>
  value === null || value === undefined ? "" : Array.isArray(value) ? value.map(plain).join(", ") : typeof value === "object" ? JSON.stringify(value) : String(value)
