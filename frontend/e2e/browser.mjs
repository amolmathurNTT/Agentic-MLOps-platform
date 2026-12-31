// Drives the Chrome or Edge that is installed on this machine, so no browser has to be downloaded.
import { chromium } from "playwright-core"

export async function open(options = {}) {
  let browser
  for (const channel of ["chrome", "msedge"]) {
    try {
      browser = await chromium.launch({ channel })
      break
    } catch (error) {
      if (channel === "msedge") throw error
    }
  }
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...options })
  const page = await context.newPage()
  const problems = []
  page.on("pageerror", (error) => problems.push(`page error: ${error.message}`))
  page.on("console", (message) => message.type() === "error" && problems.push(`console: ${message.text()}`))
  return { browser, page, problems }
}

/** Things that must hold on every page. */
export const inspect = (page) => page.evaluate(() => {
  const found = []
  if (document.documentElement.scrollWidth > innerWidth) found.push(`scrolls sideways: ${document.documentElement.scrollWidth} > ${innerWidth}`)
  if (document.querySelectorAll("h1").length !== 1) found.push("needs one h1")
  for (const e of document.querySelectorAll("button, input, select, textarea")) {
    const box = e.getBoundingClientRect()
    if (box.width && !e.closest(".react-flow") && box.height < 43.5) found.push(`small target: ${e.textContent || e.name}`)
    const name = e.textContent?.trim() || e.getAttribute("aria-label") || (e.labels?.length && e.labels[0].textContent)
    if (!name) found.push(`no name: ${e.outerHTML.slice(0, 80)}`)
  }
  return found
})
