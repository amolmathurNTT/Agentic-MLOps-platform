import { QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import type {
  ApprovalOut, CatalogOut, ConnectorOut, Decision, EventOut, ExperimentOut, ModelOut, MonitoredModel, Outcomes, PlatformOut, ProjectOut,
  QuestionOut, RolledBack, RunCreated, RunOut, RunSummary, Saved, Service,
} from "@/api-types"

/** The message comes from the platform and is written for the user. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

async function call<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  let reply: Response
  try {
    reply = await fetch(`/api${path}`, {
      method, body: body === undefined ? undefined : JSON.stringify(body),
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    })
  } catch {
    throw new ApiError("The platform does not answer. Is it running?", 0)
  }
  const text = await reply.text()
  if (reply.ok) return (text ? JSON.parse(text) : null) as T
  let detail = `The platform answered with an error (${reply.status}).`
  try {
    detail = JSON.parse(text).detail ?? detail
  } catch {
    // not from the platform itself, for example from a proxy
  }
  throw new ApiError(detail, reply.status)
}

export const makeQueryClient = () =>
  new QueryClient({ defaultOptions: { queries: { staleTime: 2000, retry: (count, error) => (error as ApiError).status === 0 && count < 2 } } })

// Reading. Version 1 has one project.

export const useProject = () =>
  useQuery({ queryKey: ["project"], staleTime: Infinity, queryFn: async () => (await call<ProjectOut[]>("/projects"))[0] ?? null })

function useOfProject<T>(name: string, refetchInterval: number | false = false, query = "") {
  const project = useProject()
  const id = project.data?.id
  const found = useQuery({ queryKey: [name, id, query], enabled: !!id, refetchInterval, queryFn: () => call<T>(`/projects/${id}/${name}${query}`) })
  if (project.data === null)
    return { data: undefined, error: new ApiError("There is no project yet. Run: python -m backend.aws.bootstrap", 404), isPending: false }
  return { data: found.data, error: project.error ?? found.error, isPending: found.isPending }
}

export const useRuns = () => useOfProject<RunSummary[]>("runs", 5000)
export const useConnectors = () => useOfProject<ConnectorOut[]>("connectors")
export const useExperiments = () => useOfProject<ExperimentOut[]>("experiments")
export const useModels = () => useOfProject<ModelOut[]>("models", 10_000)
export const useMonitoring = (days: number) => useOfProject<MonitoredModel[]>("monitoring", 5000, `?days=${days}`)
export const useCatalog = () => useQuery({ queryKey: ["catalog"], staleTime: Infinity, queryFn: () => call<CatalogOut[]>("/connectors/catalog") })
export const useRun = (id: string) => useQuery({ queryKey: ["run", id], queryFn: () => call<RunOut>(`/runs/${id}`) })
export const useQuestions = () => useQuery({ queryKey: ["questions"], refetchInterval: 5000, queryFn: () => call<QuestionOut[]>("/questions") })
export const useApprovals = (status: "pending" | "decided" = "pending") =>
  useQuery({ queryKey: ["approvals", status], refetchInterval: 5000, queryFn: () => call<ApprovalOut[]>(`/approvals?status=${status}`) })
export const usePlatform = () => useQuery({ queryKey: ["platform"], queryFn: () => call<PlatformOut>("/platform") })
export const useServices = () => useQuery({ queryKey: ["services"], refetchInterval: 15_000, queryFn: () => call<Service[]>("/platform/services") })

// Changing. Everything is read again afterwards, also after an error: the page may have been out of date.

function useChange<Input, Result>(change: (input: Input) => Promise<Result>) {
  const client = useQueryClient()
  return useMutation<Result, ApiError, Input>({
    mutationFn: change,
    // The button stays busy until this is done, so without the slow check of all services
    onSettled: () => client.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "services" }),
  })
}

export const useStartRun = () => {
  const project = useProject()
  return useChange((text: string) => call<RunCreated>(`/projects/${project.data?.id}/requests`, "POST", { text }))
}
export const useCancel = () => useChange((id: string) => call<null>(`/runs/${id}/cancel`, "POST"))
export const useAnswer = () => useChange(({ id, text }: { id: string; text: string }) => call<null>(`/questions/${id}/answer`, "POST", { text }))
export const useDecide = () => useChange(({ id, ...body }: { id: string } & Decision) => call<null>(`/approvals/${id}/decision`, "POST", body))
export const useProbe = () => useChange((id: string) => call<ConnectorOut>(`/connectors/${id}/probe`, "POST"))
export const useConnect = () => {
  const project = useProject()
  return useChange(({ id, impl, config }: { id?: string; impl: string; config: Record<string, unknown> }) =>
    id ? call<ConnectorOut>(`/connectors/${id}`, "PUT", { config }) : call<ConnectorOut>(`/projects/${project.data?.id}/connectors`, "POST", { impl, config }))
}
export const useRollback = () => useChange((id: string) => call<RolledBack>(`/models/${id}/rollback`, "POST"))
export const useCheckNow = () => useChange((id: string) => call<null>(`/models/${id}/drift-checks`, "POST"))
export const useUpload = () => useChange(({ id, ...body }: { id: string } & Outcomes) => call<Saved>(`/models/${id}/ground-truth`, "POST", body))

/** Events of a run as they happen. The browser reconnects by itself and continues after the last event it has seen. */
export function useRunEvents(id: string) {
  const client = useQueryClient()
  const [state, setState] = useState<{ events: EventOut[]; live: boolean; ended: boolean }>({ events: [], live: false, ended: false })
  useEffect(() => {
    setState({ events: [], live: false, ended: false })
    const source = new EventSource(`/api/runs/${id}/events`)
    let waiting: EventOut[] = []
    let timer = 0
    const show = () => {
      timer = 0
      const arrived = waiting
      waiting = []
      setState((old) => {
        const events = [...old.events]
        for (const event of arrived) if (event.id > (events.at(-1)?.id ?? 0)) events.push(event) // each one once, also after a reconnect
        return { ...old, events }
      })
    }
    source.onopen = () => setState((old) => ({ ...old, live: true }))
    source.onerror = () => setState((old) => ({ ...old, live: false }))
    source.addEventListener("agent", (message) => {
      waiting.push(JSON.parse(message.data))
      timer ||= window.setTimeout(show, 50) // a finished run sends hundreds at once
    })
    source.addEventListener("run", () => {
      for (const key of [["run", id], ["questions"], ["approvals"], ["runs"]]) void client.invalidateQueries({ queryKey: key })
    })
    source.addEventListener("end", () => {
      source.close()
      setState((old) => ({ ...old, live: false, ended: true }))
    })
    return () => {
      source.close()
      clearTimeout(timer)
    }
  }, [id, client])
  return state
}
