import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Sparkles, Trash2, Wand2 } from 'lucide-react'
import { del, get, post } from '@/api/client'
import { Page } from '@/components/Layout'
import { AiLanguageSelect, languageField } from '@/components/AiLanguageSelect'
import { Badge, Button, ConfirmDialog, Empty, ErrorState, Field, Loading, Modal, PageHeader, Segmented, Spinner } from '@/components/ui'
import { useToast } from '@/contexts/toast'
import { tt } from '@/i18n'

export type BuildStatus = 'outlining' | 'outline_ready' | 'failed'
export interface BuildSummary { id: string; title: string; status: BuildStatus; error: string; modules: number; lessons: number; created_at: string; updated_at: string }
interface SourceDoc { id: string; filename: string; title: string; status: 'processing' | 'ready' | 'failed'; chunk_count: number }
type Level = 'beginner' | 'intermediate' | 'advanced'

export const BUILDS_KEY = ['teach-builds']

export function BuildStatusBadge({ status }: { status: BuildStatus }) {
  if (status === 'outlining') return <Badge tone="accent" className="gap-1.5"><Spinner className="h-3 w-3" /> {tt("Writing the outline")}</Badge>
  if (status === 'outline_ready') return <Badge tone="good">{tt("Outline ready for review")}</Badge>
  return <Badge tone="bad">{tt("Failed")}</Badge>
}

/** Course builder: the creator's generation runs. A run starts from ready sources; the outline is written in the
 * background, then reviewed and edited on the build page. */
export default function Builder() {
  const qc = useQueryClient()
  const toast = useToast()
  const [creating, setCreating] = useState(false)
  const [rm, setRm] = useState<BuildSummary | null>(null)
  const q = useQuery({
    queryKey: BUILDS_KEY, queryFn: () => get<{ builds: BuildSummary[] }>('/teach/builds'),
    refetchInterval: (query) => (query.state.data?.builds.some((b) => b.status === 'outlining') ? 3000 : false),
  })
  const remove = useMutation({
    mutationFn: (b: BuildSummary) => del(`/teach/builds/${b.id}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: BUILDS_KEY }); setRm(null) },
    onError: (e) => toast.err(e instanceof Error ? e.message : tt("Failed")),
  })

  if (q.isLoading) return <Loading />
  if (q.error || !q.data) return <ErrorState error={q.error} retry={q.refetch} />
  const builds = q.data.builds
  const newButton = <button className="btn btn-primary gap-1.5" onClick={() => setCreating(true)}><Wand2 size={15} /> {tt("New course from sources")}</button>
  return (
    <Page>
      <PageHeader title={tt("Course builder")} subtitle={tt("Turn your sources into a course. The builder drafts an outline from your material; you review and edit it before anything else is generated.")} actions={newButton} />
      {builds.length === 0 ? <div className="card"><Empty title={tt("No courses in progress")} icon={<Sparkles size={28} />} action={newButton}>{tt("Upload your material on the Sources page, then start a course from it here.")}</Empty></div> : (
        <div className="card divide-y divide-line">
          {builds.map((b) => (
            <div key={b.id} className="flex flex-wrap items-center gap-3 p-4">
              <div className="min-w-0 flex-1">
                <Link to={`/teach/builder/${b.id}`} dir="auto" className="block truncate font-medium hover:text-accent">{b.title || tt("Untitled course")}</Link>
                <p className="text-xs text-muted">{new Date(b.created_at).toLocaleDateString()}{b.status === 'outline_ready' && <> · {tt("{m} modules, {l} lessons", { m: b.modules, l: b.lessons })}</>}</p>
                {b.status === 'failed' && <p role="alert" className="mt-1 text-sm text-bad">{b.error}</p>}
              </div>
              <BuildStatusBadge status={b.status} />
              <button className="btn btn-ghost btn-icon h-8 w-8 text-bad" aria-label={tt("Delete")} onClick={() => setRm(b)}><Trash2 size={14} /></button>
            </div>
          ))}
        </div>
      )}
      {creating && <NewBuild onClose={() => setCreating(false)} />}
      <ConfirmDialog open={!!rm} onClose={() => setRm(null)} busy={remove.isPending} onConfirm={() => rm && remove.mutate(rm)} title={tt("Delete “{name}”?", { name: rm?.title || tt("Untitled course") })} message={tt("The outline and everything generated in this run are removed. Your sources are kept.")} />
    </Page>
  )
}

function NewBuild({ onClose }: { onClose(): void }) {
  const nav = useNavigate()
  const qc = useQueryClient()
  const sources = useQuery({ queryKey: ['teach-sources'], queryFn: () => get<{ documents: SourceDoc[] }>('/teach/sources') })
  const [picked, setPicked] = useState<string[]>([])
  const [titleHint, setTitleHint] = useState('')
  const [language, setLanguage] = useState('')
  const [level, setLevel] = useState<Level>('beginner')
  const [prior, setPrior] = useState('')
  const [goal, setGoal] = useState('')
  const [hours, setHours] = useState('')
  const [checks, setChecks] = useState({ lesson_checks: true, module_tests: true, final_exam: false })
  const [error, setError] = useState('')
  const create = useMutation({
    mutationFn: () => post<{ build: BuildSummary }>('/teach/builds', {
      source_document_ids: picked, title_hint: titleHint.trim(), ...languageField(language),
      audience: { level, goal: goal.trim(), prior_knowledge: prior.split('\n').map((s) => s.trim()).filter(Boolean).slice(0, 10) },
      time_budget_minutes: hours ? Math.round(Number(hours) * 60) : null, assessments: checks,
    }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: BUILDS_KEY }); nav(`/teach/builder/${r.build.id}`) },
    onError: (e) => setError(e instanceof Error ? e.message : tt("Failed")),
  })
  const ready = sources.data?.documents.filter((d) => d.status === 'ready') ?? []
  const hoursOk = !hours || (Number(hours) >= 0.25 && Number(hours) <= 100)
  const toggle = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id].slice(0, 20)))
  return (
    <Modal open onClose={onClose} wide title={tt("New course from sources")}
      footer={<><button className="btn" onClick={onClose}>{tt("Cancel")}</button><Button className="btn-primary gap-1.5" loading={create.isPending} disabled={!picked.length || !hoursOk} onClick={() => create.mutate()}><Wand2 size={14} /> {tt("Draft the outline")}</Button></>}>
      <div className="space-y-4">
        <div>
          <span className="label">{tt("Sources")}</span>
          {sources.isLoading ? <Loading /> : ready.length === 0 ? (
            <p className="text-sm text-muted">{tt("No sources are ready yet.")} <Link className="text-accent" to="/teach/sources">{tt("Upload material")}</Link></p>
          ) : (
            <div className="max-h-56 divide-y divide-line overflow-y-auto rounded-lg border border-line">
              {ready.map((d) => (
                <label key={d.id} className="flex cursor-pointer items-center gap-3 p-2.5 hover:bg-raised">
                  <input type="checkbox" checked={picked.includes(d.id)} onChange={() => toggle(d.id)} />
                  <span dir="auto" className="min-w-0 flex-1 truncate text-sm">{d.title || d.filename}</span>
                  <span className="text-xs text-muted">{tt("{n} sections", { n: d.chunk_count })}</span>
                </label>
              ))}
            </div>
          )}
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={tt("Working title (optional)")}><input className="field" dir="auto" maxLength={200} value={titleHint} onChange={(e) => setTitleHint(e.target.value)} /></Field>
          <Field label={tt("Course language")}><AiLanguageSelect value={language} onChange={setLanguage} /></Field>
          <div><span className="label">{tt("Learners' level")}</span>
            <Segmented<Level> label={tt("Learners' level")} value={level} onChange={setLevel} options={[{ value: 'beginner', label: tt("Beginner") }, { value: 'intermediate', label: tt("Intermediate") }, { value: 'advanced', label: tt("Advanced") }]} /></div>
          <Field label={tt("Total length in hours (optional)")} hint={hoursOk ? tt("Leave empty to let the material decide.") : tt("Between 0.25 and 100 hours.")}>
            <input className="field" type="number" min={0.25} max={100} step={0.25} value={hours} onChange={(e) => setHours(e.target.value)} /></Field>
        </div>
        <Field label={tt("What learners already know (one per line, optional)")}><textarea className="field" dir="auto" rows={2} value={prior} onChange={(e) => setPrior(e.target.value)} /></Field>
        <Field label={tt("Learners' goal (optional)")}><input className="field" dir="auto" maxLength={500} value={goal} onChange={(e) => setGoal(e.target.value)} /></Field>
        <div>
          <span className="label">{tt("Assessments to generate later")}</span>
          <div className="flex flex-wrap gap-4 text-sm">
            {([['lesson_checks', tt("A short check after each lesson")], ['module_tests', tt("A test per module")], ['final_exam', tt("A final exam")]] as const).map(([k, label]) => (
              <label key={k} className="flex items-center gap-2"><input type="checkbox" checked={checks[k]} onChange={(e) => setChecks({ ...checks, [k]: e.target.checked })} />{label}</label>
            ))}
          </div>
        </div>
        {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      </div>
    </Modal>
  )
}
