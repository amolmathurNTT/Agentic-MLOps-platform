// node e2e/pages.mjs <url> <folder>: a picture of every page, wide and narrow, light and dark, and a few checks.
import { mkdirSync } from "node:fs"
import { inspect, open } from "./browser.mjs"

const [url, folder] = process.argv.slice(2)
mkdirSync(folder, { recursive: true })
const project = (await (await fetch(`${url}/api/projects`)).json())[0].id
const runs = await (await fetch(`${url}/api/projects/${project}/runs`)).json()
const run = (runs.find((r) => r.message?.includes("is in use")) ?? runs[0])?.id
const pages = { home: "/", questions: "/questions", approvals: "/approvals", experiments: "/experiments", models: "/models", monitoring: "/monitoring", connectors: "/connectors", settings: "/settings", nowhere: "/nowhere" }
if (run) Object.assign(pages, { run: `/runs/${run}`, activity: `/runs/${run}?show=activity`, decisions: `/runs/${run}?show=decisions` })

const looks = { wide: { colorScheme: "light" }, phone: { colorScheme: "dark", viewport: { width: 375, height: 800 } } }
let bad = 0
for (const [look, options] of Object.entries(looks)) { // one after the other, two browsers need much memory
  const { browser, page, problems } = await open(options)
  for (const [name, path] of Object.entries(pages)) {
    await page.goto(url + path)
    await page.getByText("Loading…").first().waitFor({ state: "detached", timeout: 15_000 })
    await page.waitForTimeout(400)
    await page.screenshot({ path: `${folder}/${name}-${look}.png`, fullPage: true })
    for (const problem of [...(await inspect(page)), ...problems.splice(0)]) {
      bad++
      console.log(`${name} (${look}): ${problem}`)
    }
  }
  await browser.close()
}
console.log(bad ? `${bad} problems` : "no problems")
process.exit(bad ? 1 : 0)
