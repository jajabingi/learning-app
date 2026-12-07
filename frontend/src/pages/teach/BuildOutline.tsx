import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowDown, ArrowUp, ChevronLeft, FileText, Plus, RotateCcw, Save, Trash2, X } from 'lucide-react'
import { get, post, put } from '@/api/client'
import { Page } from '@/components/Layout'
import { Badge, Button, ConfirmDialog, ErrorState, Field, Loading, PageHeader, Spinner, cx } from '@/components/ui'
import { useToast } from '@/contexts/toast'
import { tt } from '@/i18n'
import { BUILDS_KEY, BuildStatusBadge, type BuildSummary } from './Builder'

interface Lesson { key: string; title: string; summary: string; objectives: string[]; estimated_minutes: number; prerequisites: string[]; source_refs: string[] }
interface Module { key: string; title: string; summary: string; objectives: string[]; lessons: Lesson[] }
interface Outline { schema_version: 1; language: string | null; title: string; subtitle: string; summary: string; objectives: string[]; modules: Module[]; gaps: { objective: string; note: string }[] }
interface SourceRef { document_id: string; document: string; heading_path: string[]; page_start: number | null; page_end: number | null }
interface Issue { severity: 'warning' | 'error'; code: string; item: string; message: string }
interface Detail { build: BuildSummary & { outline: Outline | null; request: Record<string, unknown> }; sources: Record<string, SourceRef>; issues: Issue[] }

/** Review warnings by code (the server's English message is the fallback for codes this screen doesn't know). */
function issueText(i: Issue, request: Record<string, unknown>): string {
  switch (i.code) {
    case 'module_objectives': return tt("A module should state 2-5 measurable objectives.")
    case 'lesson_without_sources': return tt("This lesson cites no source material; its content would not be grounded.")
    case 'missing_sources': return tt("Some of this lesson's source material was deleted or re-processed.")
    case 'time_budget': return tt("The lessons' length is far from the planned {n} minutes.", { n: String(request.time_budget_minutes ?? '') })
    default: return i.message
  }
}
const lines = (s: string) => s.split('\n').map((x) => x.trim()).filter(Boolean)
const newLesson = (): Lesson => ({ key: '', title: tt("New lesson"), summary: '', objectives: [], estimated_minutes: 15, prerequisites: [], source_refs: [] })
const move = <T,>(xs: T[], i: number, d: number): T[] => { const ys = [...xs]; const j = i + d; if (j < 0 || j >= ys.length) return ys; [ys[i], ys[j]] = [ys[j], ys[i]]; return ys }

/** Course builder, outline review: the generated outline is a draft. The creator edits titles, objectives, order and
 * lengths, removes source references or whole lessons, and saves. Nothing becomes a course yet. */
export default function BuildOutline() {
  const { id } = useParams()
  const qc = useQueryClient()
  const toast = useToast()
  const key = ['teach-build', id]
  const q = useQuery({
    queryKey: key, queryFn: () => get<Detail>(`/teach/builds/${id}`),
    refetchInterval: (query) => (query.state.data?.build.status === 'outlining' ? 2500 : false),
  })
  const [draft, setDraft] = useState<Outline | null>(null)
  const [dirty, setDirty] = useState(false)
  const [confirmRegen, setConfirmRegen] = useState(false)
  const server = q.data?.build
  useEffect(() => { if (server && !dirty) setDraft(server.outline) }, [server?.updated_at, server?.status]) // eslint-disable-line react-hooks/exhaustive-deps

  const done = (d: Detail) => { qc.setQueryData(key, d); qc.invalidateQueries({ queryKey: BUILDS_KEY }); setDirty(false); setDraft(d.build.outline) }
  const err = (e: unknown) => toast.err(e instanceof Error ? e.message : tt("Failed"))
  const save = useMutation({ mutationFn: () => put<Detail>(`/teach/builds/${id}/outline`, draft), onSuccess: (d) => { done(d); toast.ok(tt("Outline saved")) }, onError: err })
  const regen = useMutation({ mutationFn: () => post<Detail>(`/teach/builds/${id}/regenerate`), onSuccess: (d) => { done(d); setConfirmRegen(false) }, onError: err })

  if (q.isLoading) return <Loading />
  if (q.error || !q.data || !server) return <ErrorState error={q.error} retry={q.refetch} />
  const { sources, issues } = q.data
  const edit = (fn: (o: Outline) => Outline) => { setDraft((o) => (o ? fn(structuredClone(o)) : o)); setDirty(true) }
  const titles = Object.fromEntries((draft?.modules ?? []).flatMap((m) => [[m.key, m.title], ...m.lessons.map((l) => [l.key, l.title])]))
  const total = draft?.modules.reduce((s, m) => s + m.lessons.reduce((a, l) => a + l.estimated_minutes, 0), 0) ?? 0

  const back = <Link to="/teach/builder" className="mb-2 inline-flex items-center gap-1 text-sm text-muted hover:text-fg"><ChevronLeft size={14} className="rtl:rotate-180" />{tt("Course builder")}</Link>
  const actions = server.outline && server.status !== 'outlining' ? (
    <div className="flex gap-2">
      <button className="btn gap-1.5" disabled={regen.isPending} onClick={() => setConfirmRegen(true)}><RotateCcw size={14} /> {tt("Generate again")}</button>
      <Button className="btn-primary gap-1.5" loading={save.isPending} disabled={!dirty} onClick={() => save.mutate()}><Save size={14} /> {tt("Save outline")}</Button>
    </div>
  ) : null

  return (
    <Page>
      {back}
      <PageHeader title={<span dir="auto">{draft?.title || server.title || tt("Untitled course")}</span>} subtitle={<BuildStatusBadge status={server.status} />} actions={actions} />
      {server.status === 'outlining' && (
        <div className="card flex items-center gap-3 p-5"><Spinner className="h-5 w-5" /><div><p className="font-medium">{tt("Writing the outline from your material…")}</p><p className="text-sm text-muted">{tt("This usually takes under a minute. You can leave this page; the outline will be waiting here.")}</p></div></div>
      )}
      {server.status === 'failed' && (
        <div className="card space-y-3 p-5">
          <p role="alert" className="text-bad">{server.error}</p>
          <Button className="gap-1.5" loading={regen.isPending} onClick={() => regen.mutate()}><RotateCcw size={14} /> {tt("Try again")}</Button>
        </div>
      )}
      {draft && server.status !== 'outlining' && (
        <div className="space-y-4">
          {issues.length > 0 && (
            <div className="card border-warn/40 p-4">
              <p className="mb-2 flex items-center gap-2 text-sm font-medium"><AlertTriangle size={15} className="text-warn" />{tt("Worth checking before you continue")}</p>
              <ul className="space-y-1 text-sm">{issues.map((i, n) => <li key={n}><span dir="auto" className="font-medium">{i.item === 'course' ? tt("Course") : titles[i.item] ?? i.item}</span>: {issueText(i, server.request)}</li>)}</ul>
            </div>
          )}
          <div className="card space-y-3 p-4">
            <Field label={tt("Course title")}><input className="field" dir="auto" maxLength={200} value={draft.title} onChange={(e) => edit((o) => ({ ...o, title: e.target.value }))} /></Field>
            <Field label={tt("Subtitle")}><input className="field" dir="auto" maxLength={300} value={draft.subtitle} onChange={(e) => edit((o) => ({ ...o, subtitle: e.target.value }))} /></Field>
            <Field label={tt("Summary")}><textarea className="field" dir="auto" rows={3} maxLength={5000} value={draft.summary} onChange={(e) => edit((o) => ({ ...o, summary: e.target.value }))} /></Field>
            <Field label={tt("Course objectives (one per line)")}><textarea className="field" dir="auto" rows={3} value={draft.objectives.join('\n')} onChange={(e) => edit((o) => ({ ...o, objectives: lines(e.target.value).slice(0, 12) }))} /></Field>
            <p className="text-sm text-muted">{tt("{m} modules, {l} lessons, about {n} minutes", { m: draft.modules.length, l: draft.modules.reduce((s, m) => s + m.lessons.length, 0), n: total })}</p>
          </div>

          {draft.modules.map((m, mi) => (
            <section key={m.key || `new-${mi}`} className="card p-4">
              <div className="mb-3 flex items-center gap-2">
                <Badge>{tt("Module {n}", { n: mi + 1 })}</Badge>
                <input className="field flex-1 font-medium" dir="auto" maxLength={200} aria-label={tt("Module title")} value={m.title} onChange={(e) => edit((o) => { o.modules[mi].title = e.target.value; return o })} />
                <Reorder up={mi > 0} down={mi < draft.modules.length - 1} onMove={(d) => edit((o) => ({ ...o, modules: move(o.modules, mi, d) }))}
                  onRemove={draft.modules.length > 1 ? () => edit((o) => ({ ...o, modules: o.modules.filter((_, i) => i !== mi) })) : undefined} />
              </div>
              <div className="mb-3 grid gap-3 sm:grid-cols-2">
                <Field label={tt("Summary")}><textarea className="field" dir="auto" rows={2} maxLength={4000} value={m.summary} onChange={(e) => edit((o) => { o.modules[mi].summary = e.target.value; return o })} /></Field>
                <Field label={tt("Objectives (one per line)")}><textarea className="field" dir="auto" rows={2} value={m.objectives.join('\n')} onChange={(e) => edit((o) => { o.modules[mi].objectives = lines(e.target.value).slice(0, 8); return o })} /></Field>
              </div>
              <ol className="space-y-2">
                {m.lessons.map((l, li) => (
                  <li key={l.key || `new-${li}`} className="rounded-lg border border-line p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs text-muted">{mi + 1}.{li + 1}</span>
                      <input className="field h-8 min-w-0 flex-1" dir="auto" maxLength={200} aria-label={tt("Lesson title")} value={l.title} onChange={(e) => edit((o) => { o.modules[mi].lessons[li].title = e.target.value; return o })} />
                      <label className="flex items-center gap-1 text-xs text-muted"><input className="field h-8 w-16 py-0" type="number" min={5} max={30} value={l.estimated_minutes}
                        onChange={(e) => edit((o) => { o.modules[mi].lessons[li].estimated_minutes = Math.min(30, Math.max(5, Number(e.target.value) || 5)); return o })} />{tt("min")}</label>
                      <Reorder up={li > 0} down={li < m.lessons.length - 1} onMove={(d) => edit((o) => { o.modules[mi].lessons = move(o.modules[mi].lessons, li, d); return o })}
                        onRemove={m.lessons.length > 1 ? () => edit((o) => { o.modules[mi].lessons = o.modules[mi].lessons.filter((_, i) => i !== li); return o }) : undefined} />
                    </div>
                    <textarea className="field mt-2 text-sm" dir="auto" rows={2} placeholder={tt("Lesson objectives (one per line)")} value={l.objectives.join('\n')} onChange={(e) => edit((o) => { o.modules[mi].lessons[li].objectives = lines(e.target.value).slice(0, 6); return o })} />
                    {l.prerequisites.length > 0 && <p className="mt-1 text-xs text-muted">{tt("Builds on:")} <span dir="auto">{l.prerequisites.map((k) => titles[k] ?? k).join(', ')}</span></p>}
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {l.source_refs.length === 0 && <span className="text-xs text-warn">{tt("No source material")}</span>}
                      {l.source_refs.map((r) => {
                        const s = sources[r]
                        return (
                          <span key={r} className={cx('inline-flex max-w-full items-center gap-1 rounded-full border px-2 py-0.5 text-xs', s ? 'border-line' : 'border-warn/40 text-warn')}>
                            <FileText size={11} className="shrink-0" />
                            <span dir="auto" className="truncate">{s ? [s.document, ...s.heading_path].join(' › ') + (s.page_start ? ` · ${tt("p. {n}", { n: s.page_start })}` : '') : tt("Deleted material")}</span>
                            <button aria-label={tt("Remove source")} className="text-muted hover:text-bad" onClick={() => edit((o) => { const x = o.modules[mi].lessons[li]; x.source_refs = x.source_refs.filter((y) => y !== r); return o })}><X size={11} /></button>
                          </span>
                        )
                      })}
                    </div>
                  </li>
                ))}
              </ol>
              {m.lessons.length < 12 && <button className="btn btn-ghost mt-2 gap-1.5 text-sm" onClick={() => edit((o) => { o.modules[mi].lessons.push(newLesson()); return o })}><Plus size={14} /> {tt("Add lesson")}</button>}
            </section>
          ))}
          {draft.modules.length < 20 && <button className="btn gap-1.5" onClick={() => edit((o) => ({ ...o, modules: [...o.modules, { key: '', title: tt("New module"), summary: '', objectives: [], lessons: [newLesson()] }] }))}><Plus size={14} /> {tt("Add module")}</button>}

          {draft.gaps.length > 0 && (
            <div className="card p-4">
              <p className="mb-1 font-medium">{tt("Not covered by your material")}</p>
              <p className="mb-2 text-sm text-muted">{tt("The builder will not invent this content. Add sources that cover it, or remove the item.")}</p>
              <ul className="space-y-1.5 text-sm">
                {draft.gaps.map((g, i) => (
                  <li key={i} className="flex items-start gap-2"><span dir="auto" className="flex-1"><span className="font-medium">{g.objective}</span>{g.note && <span className="text-muted"> · {g.note}</span>}</span>
                    <button aria-label={tt("Remove")} className="text-muted hover:text-bad" onClick={() => edit((o) => ({ ...o, gaps: o.gaps.filter((_, j) => j !== i) }))}><X size={14} /></button></li>
                ))}
              </ul>
            </div>
          )}
          <p className="text-sm text-muted">{tt("Next step: lessons are written from this outline, one at a time, using the cited material. Coming soon.")}</p>
        </div>
      )}
      <ConfirmDialog open={confirmRegen} onClose={() => setConfirmRegen(false)} busy={regen.isPending} onConfirm={() => regen.mutate()} danger={false} confirmLabel={tt("Generate again")}
        title={tt("Generate the outline again?")} message={tt("A new outline replaces this one, including your edits.")} />
    </Page>
  )
}

function Reorder({ up, down, onMove, onRemove }: { up: boolean; down: boolean; onMove(d: number): void; onRemove?: () => void }) {
  return (
    <span className="flex shrink-0 items-center">
      <button className="btn btn-ghost btn-icon h-8 w-8" disabled={!up} aria-label={tt("Move up")} onClick={() => onMove(-1)}><ArrowUp size={14} /></button>
      <button className="btn btn-ghost btn-icon h-8 w-8" disabled={!down} aria-label={tt("Move down")} onClick={() => onMove(1)}><ArrowDown size={14} /></button>
      {onRemove && <button className="btn btn-ghost btn-icon h-8 w-8 text-bad" aria-label={tt("Delete")} onClick={onRemove}><Trash2 size={14} /></button>}
    </span>
  )
}
