import type { Outcome } from "@/api-types"

const MOST = 10_000

/** Two columns: the number of the row and what really happened. A first line with names is skipped. Throws an Error for the user. */
export function readOutcomes(text: string): Outcome[] {
  const lines = text.replace(/^\uFEFF/, "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
  const separator = lines[0]?.includes(";") ? ";" : lines[0]?.includes("\t") ? "\t" : ","
  const rows = lines.map((line, i) => {
    const cells = line.split(separator).map((cell) => cell.trim().replace(/^"(.*)"$/, "$1"))
    if (cells.length !== 2 || !cells[0]) throw new Error(`Line ${i + 1} needs exactly two values: the entity_id and the outcome.`)
    return { entity_id: cells[0], actual: cells[1] }
  })
  if (rows[0]?.entity_id.toLowerCase() === "entity_id") rows.shift()
  if (rows.length === 0) throw new Error("The file has no rows.")
  if (rows.length > MOST) throw new Error(`At most ${MOST.toLocaleString("en")} rows at once. This file has ${rows.length.toLocaleString("en")}.`)
  return rows
}
