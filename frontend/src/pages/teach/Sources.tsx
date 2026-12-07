import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { FileText, RotateCcw, Trash2, Upload, Wand2 } from 'lucide-react'
import { del, get, post, uploadWithProgress } from '@/api/client'
import { Page } from '@/components/Layout'
import { Badge, ConfirmDialog, Empty, ErrorState, Loading, Modal, PageHeader, ProgressBar, Spinner } from '@/components/ui'
import { useToast } from '@/contexts/toast'
import { tt } from '@/i18n'

interface SourceDoc {
  id: string; filename: string; title: string; media_type: string; size_bytes: number; status: 'processing' | 'ready' | 'failed'
  error: string; pages: number | null; char_count: number; chunk_count: number; created_at: string
}
interface Chunk { id: string; ordinal: number; heading_path: string[]; page_start: number | null; page_end: number | null; tokens: number; text: string }

const ACCEPT = '.pdf,.docx,.pptx,.md,.markdown,.txt'
const KEY = ['teach-sources']
const size = (b: number) => (b < 1024 * 1024 ? `${Math.max(1, Math.round(b / 1024))} KB` : `${(b / 1024 / 1024).toFixed(1)} MB`)

/** Course builder, step 1: the creator's source material. Text extraction runs in the background; the list polls
 * while anything is still processing. */
export default function Sources() {
  const qc = useQueryClient()
  const toast = useToast()
  const input = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState<{ name: string; pct: number } | null>(null)
  const [preview, setPreview] = useState<SourceDoc | null>(null)
  const [rm, setRm] = useState<SourceDoc | null>(null)
  const q = useQuery({
    queryKey: KEY, queryFn: () => get<{ documents: SourceDoc[] }>('/teach/sources'),
    refetchInterval: (query) => (query.state.data?.documents.some((d) => d.status === 'processing') ? 2000 : false),
  })
  const refresh = () => qc.invalidateQueries({ queryKey: KEY })
  const err = (e: unknown) => toast.err(e instanceof Error ? e.message : tt("Failed"))
  const retry = useMutation({ mutationFn: (d: SourceDoc) => post(`/teach/sources/${d.id}/retry`, {}), onSuccess: refresh, onError: err })
  const remove = useMutation({ mutationFn: (d: SourceDoc) => del(`/teach/sources/${d.id}`), onSuccess: () => { refresh(); setRm(null) }, onError: err })

  async function onFiles(files: FileList | null) {
    for (const f of Array.from(files ?? [])) {
      setUploading({ name: f.name, pct: 0 })
      try {
        const r = await uploadWithProgress<{ duplicate: boolean }>('/teach/sources', f, (pct) => setUploading({ name: f.name, pct }))
        if (r.duplicate) toast.ok(tt("“{name}” is already in your sources.", { name: f.name }))
      } catch (e) { err(e) }
    }
    setUploading(null)
    if (input.current) input.current.value = ''
    refresh()
  }

  if (q.isLoading) return <Loading />
  if (q.error || !q.data) return <ErrorState error={q.error} retry={q.refetch} />
  const docs = q.data.documents
  const uploadButton = <button className="btn btn-primary gap-1.5" disabled={!!uploading} onClick={() => input.current?.click()}><Upload size={15} /> {tt("Upload files")}</button>
  return (
    <Page>
      <PageHeader title={tt("Sources")} subtitle={tt("Upload your own material: lecture notes, slides, book chapters. The course builder will turn it into a course. PDF, Word, PowerPoint, Markdown or text, up to 25 MB each.")} actions={<div className="flex gap-2">{docs.some((d) => d.status === 'ready') && <Link to="/teach/builder" className="btn gap-1.5"><Wand2 size={15} /> {tt("Build a course")}</Link>}{uploadButton}</div>} />
      <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => onFiles(e.target.files)} />
      {uploading && <div className="card mb-4 p-4"><p className="mb-2 text-sm" dir="auto">{tt("Uploading {name}…", { name: uploading.name })}</p><ProgressBar value={uploading.pct} /></div>}
      {docs.length === 0 ? <div className="card"><Empty title={tt("No sources yet")} icon={<FileText size={28} />} action={uploadButton}>{tt("Start with the material you would teach from. Text-based PDFs work; scanned pages are not supported yet.")}</Empty></div> : (
        <div className="card divide-y divide-line">
          {docs.map((d) => (
            <div key={d.id} className="flex flex-wrap items-center gap-3 p-4">
              <FileText size={18} className="shrink-0 text-muted" />
              <div className="min-w-0 flex-1">
                <p dir="auto" className="truncate font-medium">{d.title || d.filename}</p>
                <p className="text-xs text-muted"><span dir="auto">{d.filename}</span> · {size(d.size_bytes)}{d.status === 'ready' && <> · {d.pages ? tt("{n} pages", { n: d.pages }) + ' · ' : ''}{tt("{n} sections", { n: d.chunk_count })}</>}</p>
                {d.status === 'failed' && <p role="alert" className="mt-1 text-sm text-bad">{d.error}</p>}
              </div>
              {d.status === 'processing' && <Badge tone="accent" className="gap-1.5"><Spinner className="h-3 w-3" /> {tt("Reading")}</Badge>}
              {d.status === 'ready' && <><Badge tone="good">{tt("Ready")}</Badge><button className="btn h-8" onClick={() => setPreview(d)}>{tt("Preview text")}</button></>}
              {d.status === 'failed' && <button className="btn h-8 gap-1.5" disabled={retry.isPending} onClick={() => retry.mutate(d)}><RotateCcw size={13} /> {tt("Try again")}</button>}
              <button className="btn btn-ghost btn-icon h-8 w-8 text-bad" aria-label={tt("Delete")} onClick={() => setRm(d)}><Trash2 size={14} /></button>
            </div>
          ))}
        </div>
      )}
      {preview && <ChunkPreview doc={preview} onClose={() => setPreview(null)} />}
      <ConfirmDialog open={!!rm} onClose={() => setRm(null)} busy={remove.isPending} onConfirm={() => rm && remove.mutate(rm)} title={tt("Delete “{name}”?", { name: rm?.title || rm?.filename || '' })} message={tt("The file and its extracted text are removed. Courses already built from it are not affected.")} />
    </Page>
  )
}

function ChunkPreview({ doc, onClose }: { doc: SourceDoc; onClose(): void }) {
  const [page, setPage] = useState(0)
  const limit = 10
  const q = useQuery({ queryKey: ['teach-source-chunks', doc.id, page], queryFn: () => get<{ total: number; chunks: Chunk[] }>(`/teach/sources/${doc.id}/chunks?offset=${page * limit}&limit=${limit}`) })
  const pages = Math.max(1, Math.ceil((q.data?.total ?? 0) / limit))
  return (
    <Modal open onClose={onClose} wide title={doc.title || doc.filename}
      footer={<><button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>{tt("Previous")}</button><span className="text-sm text-muted">{page + 1} / {pages}</span><button className="btn" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>{tt("Next")}</button></>}>
      <p className="mb-3 text-sm text-muted">{tt("This is the text the course builder will work from, split into sections by the document's headings, slides or pages.")}</p>
      {q.isLoading ? <Loading /> : q.error ? <ErrorState error={q.error} retry={q.refetch} /> : (
        <div className="space-y-3">
          {q.data!.chunks.map((c) => (
            <section key={c.id} className="rounded-lg border border-line p-3">
              <p className="mb-1 text-xs text-muted" dir="auto">{c.heading_path.join(' › ') || tt("(no heading)")}{c.page_start ? ` · ${c.page_start === c.page_end ? tt("page {n}", { n: c.page_start }) : tt("pages {a}–{b}", { a: c.page_start, b: c.page_end ?? c.page_start })}` : ''}</p>
              <p dir="auto" className="whitespace-pre-wrap text-sm">{c.text}</p>
            </section>
          ))}
        </div>
      )}
    </Modal>
  )
}
