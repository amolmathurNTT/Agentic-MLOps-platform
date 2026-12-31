// node e2e/journey.mjs <url> <folder for pictures>: what a user does, from connecting data to a watched model.
// Started by tests/integration/test_ui.py, which runs the platform and passes the login of the test database in LOGIN.
import assert from "node:assert/strict"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { inspect, open } from "./browser.mjs"

const [url, folder] = process.argv.slice(2)
const login = JSON.parse(process.env.LOGIN)
mkdirSync(folder, { recursive: true })
const started = Date.now()
const { browser, page, problems } = await open()
page.setDefaultTimeout(30_000)
const LONG = { timeout: 240_000 } // training in real containers

const button = (name) => page.getByRole("button", { name, exact: true })
const go = (name) => page.getByRole("navigation").getByRole("link", { name }).click()
async function step(name) {
  const found = [...(await inspect(page)), ...problems.splice(0)]
  await page.screenshot({ path: join(folder, `${name}.png`), fullPage: true })
  assert.deepEqual(found, [], name)
  console.log(`${((Date.now() - started) / 1000).toFixed(0)}s ${name}`)
}

try {
  // Without data, nothing can start
  await page.goto(url)
  await page.getByText("No data source is connected yet").waitFor()
  await page.getByRole("link", { name: "Connect one first" }).click()
  for (const [label, value] of [["Host", login.host], ["Port", login.port], ["Database", login.database], ["Schema", login.schema], ["User", login.user]])
    await page.getByLabel(label, { exact: true }).fill(String(value))
  await page.getByLabel("Password").fill("wrong")
  await button("Connect and check").click()
  await page.getByText("Cannot be used").waitFor()
  await step("1-wrong-password")
  for (const [label, value] of [["Host", login.host], ["Port", login.port], ["Database", login.database], ["Schema", login.schema], ["User", login.user], ["Password", login.password]])
    await page.getByLabel(label, { exact: true }).fill(String(value))
  await button("Save and check").click()
  await page.getByText("Connected", { exact: true }).waitFor()
  await step("2-connected")

  // A request, and the questions of the supervisor
  await go("Runs")
  await button("Predict which customers will churn").click()
  await button("Start").click()
  await page.getByLabel(/Is that what you mean by churn/).fill("Yes")
  await step("3-questions")
  await page.locator("form", { hasText: "Is that what you mean" }).getByRole("button", { name: "Send answer" }).click()
  await page.getByLabel(/Which mistake costs you more/).fill("Missing a customer who leaves")
  await page.locator("form", { hasText: "Which mistake costs you more" }).getByRole("button", { name: "Send answer" }).click()

  // The plan. Live: nobody reloads the page
  await button("Approve plan").waitFor()
  await page.getByRole("link", { name: /Approvals 1/ }).waitFor()
  await step("4-plan")
  await button("Approve plan").click()
  await page.getByRole("tab", { name: "Agent activity" }).click()
  await page.getByText("Live", { exact: true }).waitFor()
  await page.getByText(/^Fit \(/).first().waitFor(LONG)
  await step("5-activity")

  // The model
  await page.getByRole("tab", { name: "Pipeline" }).click()
  await button("Put into use").waitFor(LONG)
  await step("6-deploy")
  await button("Put into use").click()
  await page.getByText("Finished", { exact: true }).waitFor(LONG)
  await page.getByText(/^Version 1 of .* is in use and is being watched/).waitFor()
  await page.getByRole("button", { name: /^Train models/ }).click()
  await page.getByText("Chosen", { exact: true }).waitFor()
  await step("7-finished")

  await go("Experiments")
  await page.getByText("The chosen model on the test data").waitFor()
  await step("8-experiments")
  await go("Models")
  const body = JSON.parse(await page.getByLabel("Example body").textContent())
  const address = (await page.getByText(/^POST http/).textContent()).replace("POST ", "")
  assert.equal(await button("Go back to the version before").count(), 0) // there is none
  await step("9-models")

  // The example on the page works, and what it does is seen on the monitoring page
  const row = body.rows[0]
  const reply = await fetch(address, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rows: Array.from({ length: 250 }, (_, i) => ({ ...row, entity_id: String(i + 1) })) }),
  })
  assert.equal(reply.status, 200)
  assert.equal((await reply.json()).predictions.length, 250)
  await go("Monitoring")
  await button("Check now").click()
  await page.getByRole("figure", { name: "Change per column" }).waitFor(LONG)
  await page.getByText(/^100% of the columns changed|^\d+% of the columns changed/).first().waitFor()
  await page.getByRole("img", { name: /^Predictions/ }).focus()
  await page.keyboard.press("ArrowLeft")
  await page.getByText(/: 250$/).waitFor()
  await page.getByLabel("Upload what really happened").setInputFiles({ name: "a.csv", mimeType: "text/csv", buffer: Buffer.from("entity_id,actual\n9001,1\n9002,0\n") })
  await page.getByText("2 outcomes saved").waitFor()
  await step("10-monitoring")

  // 250 equal customers are far from the training data, so the platform proposes to train again
  await go("Approvals")
  await button("Train again").waitFor(LONG)
  await step("11-train-again")
  await button("Keep the model as it is").click()
  await page.getByRole("alertdialog").getByRole("button", { name: "Keep the model as it is" }).click()
  await page.getByText("Nothing waits for your approval.").waitFor()

  // A run that is cancelled
  await go("Runs")
  await page.getByLabel("Your request").fill("Something else")
  await button("Start").click()
  await button("Cancel run").click()
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel run" }).click()
  await page.getByText("Cancelled", { exact: true }).waitFor()
  await go("Settings")
  await page.getByRole("region", { name: "Services" }).waitFor()
  assert.equal(await page.getByText("Down", { exact: true }).count(), 0)
  await step("12-settings")
} catch (error) {
  await page.screenshot({ path: join(folder, "failed.png"), fullPage: true })
  console.log("page:", page.url(), problems)
  console.log(error)
  process.exitCode = 1
} finally {
  await browser.close()
}
