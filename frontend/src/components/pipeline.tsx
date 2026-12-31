import { type Edge, Handle, type Node, type NodeProps, Position, ReactFlow } from "@xyflow/react"
import { useLayoutEffect, useMemo, useRef, useState } from "react"
import type { RunOut } from "@/api-types"
import { StagePanel, stopState } from "@/components/stage"
import { State } from "@/components/ui"
import { layout, STOP, type Stop, stops } from "@/lib/graph"
import { say } from "@/lib/words"

type StopNode = Node<{ stop: Stop; chosen: boolean; choose: (key: string) => void }, "stop">

function StopBox({ data: { stop, chosen, choose } }: NodeProps<StopNode>) {
  const [tone, word] = stopState[stop.status]
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <button
        type="button" aria-pressed={chosen} onClick={() => choose(stop.key)} style={{ width: STOP.width, height: STOP.height, pointerEvents: "all" }}
        className={`nodrag nopan grid content-center gap-0.5 border-2 px-4 text-left ${stop.status === "needs_user" || stop.status === "failed" ? "border-signal" : stop.status === "waiting" || stop.status === "not_reached" ? "border-line" : "border-ink"} ${chosen ? "bg-ink text-page [&_*]:text-page" : "bg-page hover:bg-panel"}`}
      >
        <span className="leading-tight font-semibold">{say(stop.key)}</span>
        <span className="flex justify-between gap-2 text-sm leading-tight"><State tone={tone}>{word}</State><span className="text-soft">{say(stop.owner)}</span></span>
      </button>
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </>
  )
}
const nodeTypes = { stop: StopBox }

const important = (all: Stop[]) =>
  (all.find((s) => s.status === "needs_user" || s.status === "failed") ?? all.find((s) => s.status === "running") ?? all.findLast((s) => s.status === "succeeded") ?? all[0]).key

export function Pipeline({ run }: { run: RunOut }) {
  const all = useMemo(() => stops(run), [run])
  const [picked, setPicked] = useState<string | null>(null) // until the user picks one, it follows the run
  const chosen = all.find((s) => s.key === picked) ?? all.find((s) => s.key === important(all))!
  const places = useMemo(() => layout(all), [all])
  const spots = [...places.values()]
  const width = Math.max(...spots.map((p) => p.x)) + STOP.width
  const height = Math.max(...spots.map((p) => p.y)) + STOP.height

  const frame = useRef<HTMLDivElement>(null)
  const [room, setRoom] = useState(width)
  useLayoutEffect(() => {
    if (!frame.current || typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver(([entry]) => setRoom(entry.contentRect.width))
    observer.observe(frame.current)
    return () => observer.disconnect()
  }, [])
  const zoom = Math.min(1, (room - 4) / width)

  const panel = useRef<HTMLDivElement>(null)
  const choose = (key: string) => {
    setPicked(key)
    // On a narrow screen the details are below the stages, out of sight
    if (window.matchMedia("(max-width: 1023px)").matches) requestAnimationFrame(() => panel.current?.scrollIntoView({ block: "start" }))
  }

  const nodes: StopNode[] = all.map((stop) => ({
    id: stop.key, type: "stop", position: places.get(stop.key)!, data: { stop, chosen: stop === chosen, choose },
    width: STOP.width, height: STOP.height, focusable: false, draggable: false, selectable: false,
  }))
  const edges: Edge[] = all.flatMap((stop) => stop.dependsOn.map((from) => ({
    id: `${from}-${stop.key}`, source: from, target: stop.key, type: "smoothstep", focusable: false,
    style: { stroke: stop.status === "waiting" || stop.status === "not_reached" ? "var(--line)" : "var(--ink)" },
  })))
  return (
    <div className="grid gap-x-12 gap-y-8 lg:grid-cols-[minmax(18.5rem,auto)_minmax(0,1fr)]">
      <div ref={frame} className="min-w-0" style={{ height: height * zoom + 24 /* room for the name of the library */, width: "100%", minWidth: `min(100%, ${width + 4}px)` }}>
        <ReactFlow
          nodes={nodes} edges={edges} nodeTypes={nodeTypes} viewport={{ x: 2, y: 2, zoom }} minZoom={0.1} nodesDraggable={false} nodesConnectable={false}
          elementsSelectable={false} panOnDrag={false} zoomOnScroll={false} zoomOnPinch={false} zoomOnDoubleClick={false} preventScrolling={false}
          nodesFocusable={false} edgesFocusable={false} aria-label="Stages of this run" proOptions={{ hideAttribution: false }}
        />
      </div>
      <div ref={panel} className="min-w-0 scroll-mt-4 lg:sticky lg:top-6 lg:max-h-[calc(100dvh-3rem)] lg:self-start lg:overflow-y-auto"><StagePanel stop={chosen} /></div>
    </div>
  )
}
