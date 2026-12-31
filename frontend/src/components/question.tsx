import { useState } from "react"
import { Link } from "react-router"
import type { QuestionOut } from "@/api-types"
import { Button, Field, Problem } from "@/components/ui"
import { useAnswer } from "@/lib/api"
import { say, time } from "@/lib/words"

export function QuestionCard({ question, showRun = false }: { question: QuestionOut; showRun?: boolean }) {
  const answer = useAnswer()
  const [text, setText] = useState("")
  return (
    <form className="grid gap-4 border-2 border-signal p-4 sm:p-6" onSubmit={(e) => { e.preventDefault(); answer.mutate({ id: question.id, text: text.trim() }) }}>
      <Field label={question.text} hint={`${say(question.agent)}, ${time(question.asked_at)}`}>
        {(field) => <textarea {...field} rows={2} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} placeholder="Your answer" />}
      </Field>
      {showRun && <p className="text-soft">For <Link to={`/runs/${question.run_id}`}>{question.request}</Link></p>}
      <Problem error={answer.error} />
      <Button type="submit" look="danger" className="w-fit" busy={answer.isPending} disabled={!text.trim()}>Send answer</Button>
    </form>
  )
}
