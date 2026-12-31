import { describe, expect, it } from "vitest"
import { top } from "@/components/charts"
import { readOutcomes } from "@/lib/csv"
import { layout, stops } from "@/lib/graph"
import { duration, milliseconds, say } from "@/lib/words"
import { sorted } from "@/pages/experiments"
import { approval, done, plan, run } from "./platform"

const states = (r: Parameters<typeof stops>[0]) => Object.fromEntries(stops(r).map((s) => [s.key, s.status]))

describe("stages of a run", () => {
  it("shows what comes before the plan, and the plan once it exists", () => {
    expect(stops(run()).map((s) => s.key)).toEqual(["clarify", "discover", "check_data", "plan"])
    expect(stops(run({ plan })).map((s) => s.key)).toEqual(["clarify", "discover", "check_data", "plan", "snapshot", "split", "train", "evaluate", "deploy"])
    expect(stops(run({ plan, trigger: "retrain" })).slice(0, 3).map((s) => [s.key, s.dependsOn])).toEqual([["propose", []], ["check_data", ["propose"]], ["snapshot", ["check_data"]]])
  })
  it("marks the stage that waits for the user", () => {
    const before = [done("clarify"), done("discover"), done("check_data"), done("plan")]
    expect(states(run({ plan, stages: before, status: "awaiting_plan_approval", approvals: [approval("plan", {})] })).plan).toBe("needs_user")
    expect(states(run({ plan, stages: before, status: "awaiting_approval", approvals: [approval("deploy", {})] })).deploy).toBe("needs_user")
    expect(states(run({ stages: [done("clarify", {}, { status: "running", result: null })], status: "awaiting_answer" })).clarify).toBe("needs_user")
  })
  it("tells failed, running and never reached apart", () => {
    const measuring = [done("train"), done("measure", {}, { status: "running", result: null })]
    expect(states(run({ plan, stages: measuring })).evaluate).toBe("running")
    expect(states(run({ plan, stages: [done("train", {}, { status: "failed", result: null })], status: "halted" })).train).toBe("failed")
    const cancelled = states(run({ plan, stages: [done("snapshot")], status: "cancelled", ended: true }))
    expect([cancelled.snapshot, cancelled.train]).toEqual(["succeeded", "not_reached"])
  })
  it("puts stages that do not depend on each other side by side", () => {
    const place = layout([{ key: "a", dependsOn: [] }, { key: "b", dependsOn: ["a"] }, { key: "c", dependsOn: ["a"] }, { key: "d", dependsOn: ["b", "c"] }])
    expect(place.get("b")!.y).toBe(place.get("c")!.y)
    expect(place.get("b")!.x).not.toBe(place.get("c")!.x)
    expect(place.get("a")!.x).toBe(place.get("d")!.x)
    expect(place.get("d")!.y).toBeGreaterThan(place.get("b")!.y)
  })
})

describe("outcomes from a file", () => {
  it("reads common kinds of CSV", () => {
    const expected = [{ entity_id: "1", actual: "0" }, { entity_id: "2", actual: "1" }]
    for (const text of ["entity_id,actual\n1,0\n2,1\n", "\uFEFFentity_id;churned\r\n1;0\r\n2;1", '"1"\t"0"\n\n"2"\t"1"']) expect(readOutcomes(text)).toEqual(expected)
  })
  it("explains what is wrong", () => {
    expect(() => readOutcomes("1,0\n2")).toThrow("Line 2")
    expect(() => readOutcomes("entity_id,actual\n")).toThrow("no rows")
    expect(() => readOutcomes("1,0\n".repeat(10_001))).toThrow("10,000")
  })
})

it("sorts trials by what is better for the measure", () => {
  const trial = (name: string, mean?: number) => ({ name, scores: mean === undefined ? {} : { m: { mean, spread: 0 }, rmse: { mean, spread: 0 } } }) as never
  const trials = [trial("low", 1), trial("none"), trial("high", 2)]
  expect(sorted(trials, "m").map((t) => t.name)).toEqual(["high", "low", "none"])
  expect(sorted(trials, "rmse").map((t) => t.name)).toEqual(["low", "high", "none"])
})

it("writes values for people", () => {
  expect(say("something_new")).toBe("Something new")
  expect([milliseconds(6338), milliseconds(45.4), milliseconds(3.21)]).toEqual(["6.3 s", "45 ms", "3.2 ms"])
  expect(duration("2026-01-01T00:00:00Z", "2026-01-01T01:01:05Z")).toBe("1 h 1 min")
  expect([top([]), top([0]), top([1000]), top([1.62]), top([37])]).toEqual([1, 1, 1000, 2, 50])
})
