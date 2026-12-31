import { Menu, X } from "lucide-react"
import { Component, lazy, type ReactNode, Suspense, useEffect, useState } from "react"
import { Link, NavLink, Route, Routes, useLocation } from "react-router"
import { Button, Page, Problem } from "@/components/ui"
import { useApprovals, useQuestions } from "@/lib/api"
import { Approvals, Questions } from "@/pages/inbox"
import { Connectors } from "@/pages/connectors"
import { Experiments } from "@/pages/experiments"
import { Home } from "@/pages/home"
import { Models } from "@/pages/models"
import { Monitoring } from "@/pages/monitoring"
import { Settings } from "@/pages/settings"

const Run = lazy(() => import("@/pages/run").then((m) => ({ default: m.Run }))) // brings the graph library with it

function Navigation({ onChoose }: { onChoose: () => void }) {
  const questions = useQuestions().data?.length ?? 0
  const approvals = useApprovals().data?.length ?? 0
  const pages: [string, string, number?][] = [
    ["/", "Runs"], ["/questions", "Questions", questions], ["/approvals", "Approvals", approvals], ["/experiments", "Experiments"],
    ["/models", "Models"], ["/monitoring", "Monitoring"], ["/connectors", "Connectors"], ["/settings", "Settings"],
  ]
  return (
    <ul className="grid">
      {pages.map(([to, name, waiting]) => (
        <li key={to}>
          <NavLink to={to} end={to === "/"} onClick={onChoose} className={({ isActive }) =>
            `flex min-h-11 items-center justify-between border-l-4 px-4 hover:bg-panel ${isActive ? "border-ink font-bold" : "border-transparent"}`}>
            {name}
            {!!waiting && <span className="min-w-6 bg-signal px-1.5 text-center text-sm font-bold text-on-signal">{waiting}<span className="sr-only"> waiting for you</span></span>}
          </NavLink>
        </li>
      ))}
    </ul>
  )
}

/** A page that breaks says so, and the menu keeps working. */
class Safe extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError = (error: Error) => ({ error })
  render() {
    if (!this.state.error) return this.props.children
    return (
      <Page title="This page has a problem">
        <Problem error={new Error(`The page could not be shown: ${this.state.error.message}. Your runs are not affected.`)} />
        <Button className="w-fit" onClick={() => location.reload()}>Load again</Button>
      </Page>
    )
  }
}

export function App() {
  const [open, setOpen] = useState(false)
  const { pathname } = useLocation()
  useEffect(() => {
    window.scrollTo(0, 0) // in braces: Chrome returns a promise, which React would take for its clean-up function
  }, [pathname])
  return (
    <div className="mx-auto max-w-[90rem] md:grid md:grid-cols-[14rem_minmax(0,1fr)]">
      <a href="#main" className="absolute -top-20 left-2 z-50 bg-ink px-4 py-2 text-page focus:top-2">Skip to content</a>
      <header className="border-b-2 border-ink md:sticky md:top-0 md:h-dvh md:overflow-y-auto md:border-r-2 md:border-b-0 md:py-6">
        <div className="flex min-h-14 items-center justify-between px-4 md:mb-6 md:min-h-0">
          <Link to="/" className="flex items-center gap-3 text-lg leading-tight font-bold"><span aria-hidden className="size-4 bg-signal" />Agentic MLOps</Link>
          <button type="button" className="grid size-11 place-items-center md:hidden" aria-expanded={open} aria-controls="navigation" onClick={() => setOpen(!open)}>
            {open ? <X aria-hidden /> : <Menu aria-hidden />}<span className="sr-only">{open ? "Close menu" : "Open menu"}</span>
          </button>
        </div>
        <nav id="navigation" aria-label="Pages" className={`${open ? "" : "max-md:hidden"} max-md:border-t max-md:border-line`}><Navigation onChoose={() => setOpen(false)} /></nav>
      </header>
      <main id="main" tabIndex={-1} className="min-w-0 px-4 py-8 outline-none sm:px-8 lg:px-12">
        <Safe key={pathname}>
          <Suspense fallback={<p className="text-soft">Loading…</p>}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/runs/:id" element={<Run />} />
              <Route path="/questions" element={<Questions />} />
              <Route path="/approvals" element={<Approvals />} />
              <Route path="/experiments" element={<Experiments />} />
              <Route path="/models" element={<Models />} />
              <Route path="/monitoring" element={<Monitoring />} />
              <Route path="/connectors" element={<Connectors />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="*" element={<Page title="Page not found"><p><Link to="/">Go to your runs</Link></p></Page>} />
            </Routes>
          </Suspense>
        </Safe>
      </main>
    </div>
  )
}
