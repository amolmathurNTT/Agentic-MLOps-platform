import { cleanup, configure } from "@testing-library/react"
import { afterEach, vi } from "vitest"

vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} })
window.scrollTo = (() => Promise.resolve()) as never // as Chrome does, although its type says that nothing comes back
Element.prototype.scrollIntoView = () => {}
window.matchMedia ??= ((query: string) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} })) as never
configure({ asyncUtilTimeout: 5000 }) // the first page that uses the graph library takes a while
afterEach(cleanup)
