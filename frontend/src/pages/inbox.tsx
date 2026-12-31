import { ApprovalCard, DecidedApprovals } from "@/components/approval"
import { QuestionCard } from "@/components/question"
import { Loaded, Page, Section } from "@/components/ui"
import { useApprovals, useQuestions } from "@/lib/api"

export function Questions() {
  return (
    <Page title="Questions" intro="Agents ask here when they need to know something that only you can tell.">
      <Loaded from={useQuestions()} empty="No open questions.">
        {(questions) => <div className="grid max-w-3xl gap-6">{questions.map((q) => <QuestionCard key={q.id} question={q} showRun />)}</div>}
      </Loaded>
    </Page>
  )
}

export function Approvals() {
  return (
    <Page title="Approvals" intro="Nothing that costs money, reads real rows or changes a model in use happens before you say yes here.">
      <Loaded from={useApprovals()} empty="Nothing waits for your approval.">
        {(approvals) => <div className="grid gap-6 [&>*]:min-w-0">{approvals.map((a) => <ApprovalCard key={a.id} approval={a} showRun />)}</div>}
      </Loaded>
      <Section title="Answered">
        <Loaded from={useApprovals("decided")} empty="You have not answered any yet.">{(approvals) => <DecidedApprovals approvals={approvals} showRun />}</Loaded>
      </Section>
    </Page>
  )
}
