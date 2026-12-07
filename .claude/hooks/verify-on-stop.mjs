// Stop: when Claude finishes a turn with uncommitted changes, verify them once (not on every edit):
//   backend changed  -> ruff on the whole backend + the pytest files related to the changed modules
//   frontend changed -> tsc type-check
// A new failure blocks the stop (exit 2) so Claude fixes it; a failure already reported for the same tree is shown to the
// user instead of looping. Results are cached per working-tree fingerprint in .claude/.cache/ (git-ignored).
// Disable for one session with CLAUDE_SKIP_VERIFY=1.
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { pendingPaths } from '../../scripts/check-secrets.mjs'
import { BACKEND, FRONTEND, ROOT, backendPython, block, notify, readInput, run, tail, tscEntry } from './lib.mjs'

if (process.env.CLAUDE_SKIP_VERIFY === '1') process.exit(0)
const input = await readInput()

let changed
try {
  changed = pendingPaths(ROOT)
} catch {
  process.exit(0)
}
const py = changed.filter((p) => p.startsWith('backend/') && p.endsWith('.py'))
const fe = changed.filter((p) => /^frontend\/(src\/.*\.(ts|tsx)|package\.json|tsconfig\.json|vite\.config\.ts)$/.test(p))
if (!py.length && !fe.length) process.exit(0)

// ---- fingerprint of the relevant changed files, so an unchanged tree is not verified twice
const h = createHash('sha256')
for (const p of [...py, ...fe].sort()) {
  const abs = path.join(ROOT, p)
  h.update(p)
  if (existsSync(abs)) h.update(`${statSync(abs).size}:${statSync(abs).mtimeMs}`)
}
const fingerprint = h.digest('hex')
const cacheDir = path.join(ROOT, '.claude', '.cache')
const cacheFile = path.join(cacheDir, 'verify.json')
let cache = {}
try {
  cache = JSON.parse(readFileSync(cacheFile, 'utf8'))
} catch { /* first run */ }
if (cache.fingerprint === fingerprint && cache.ok) process.exit(0)

// ---- which tests relate to the changed backend files
const FULL = Symbol('full suite')
// Changes here can affect any test: run everything.
const GLOBAL = [/^backend\/app\/(core|models)\//, /^backend\/app\/(main|bootstrap)\.py$/, /^backend\/app\/api\/deps\.py$/, /^backend\/migrations\//, /^backend\/tests\/conftest\.py$/]
// The generation contract: AI prompts/validation and the block schemas generated content must pass.
const CONTRACT = [/^backend\/app\/services\/ai\//, /^backend\/app\/services\/lms_blocks\.py$/, /^backend\/app\/schemas\//, /^backend\/app\/api\/routes\/(teach_)?ai\.py$/]
const testsDir = path.join(BACKEND, 'tests')
const allTests = existsSync(testsDir) ? readdirSync(testsDir).filter((f) => /^test_.*\.py$/.test(f)) : []
const contractTests = allTests.filter((f) => /^test_(ai_|student_tutor|generation|course_gen|ingest)/.test(f))

function relatedTests(files) {
  const picked = new Set()
  for (const f of files) {
    if (GLOBAL.some((re) => re.test(f))) return FULL
    if (CONTRACT.some((re) => re.test(f))) contractTests.forEach((t) => picked.add(t))
    const base = path.posix.basename(f, '.py')
    if (f.startsWith('backend/tests/')) {
      if (base.startsWith('test_')) picked.add(`${base}.py`)
      continue
    }
    const tokens = base.split('_').filter((t) => t.length >= 3)
    for (const t of allTests) if (t.includes(base) || tokens.some((tok) => t.slice(5, -3).split('_').includes(tok))) picked.add(t)
  }
  // nothing maps to this module (e.g. a new file): the full suite is the only honest check
  return picked.size ? [...picked].sort() : FULL
}

const failures = []
const passed = []

if (py.length) {
  const python = backendPython()
  if (!python) {
    failures.push('backend/.venv not found: cannot lint or test the backend changes (see CONTRIBUTING.md "Setup").')
  } else {
    const lint = run(python, ['-m', 'ruff', 'check', '--output-format', 'concise', '.'], { cwd: BACKEND, timeoutMs: 120_000 })
    if (lint.code === 0) passed.push('ruff')
    else failures.push(`ruff (backend):\n${tail(lint.out, 2500)}`)

    const tests = relatedTests(py)
    const args = ['-m', 'pytest', '-q', '-x', '--tb=short', '--disable-warnings', '-p', 'no:cacheprovider',
      ...(tests === FULL ? [] : tests.map((t) => `tests/${t}`))]
    const t = run(python, args, { cwd: BACKEND, timeoutMs: 540_000 })
    const label = tests === FULL ? 'pytest (full suite)' : `pytest (${tests.join(', ')})`
    if (t.code === 0) passed.push(label)
    else failures.push(`${label}${t.timedOut ? ' timed out' : ' failed'}:\n${tail(t.out)}`)
  }
}

if (fe.length) {
  const tsc = tscEntry()
  if (!tsc) {
    failures.push('frontend/node_modules not found: run `npm install` in frontend/ to type-check the changes.')
  } else {
    const r = run(process.execPath, [tsc, '-b', '--noEmit'], { cwd: FRONTEND, timeoutMs: 240_000 })
    if (r.code === 0) passed.push('tsc')
    else failures.push(`tsc (frontend):\n${tail(r.out)}`)
  }
}

mkdirSync(cacheDir, { recursive: true })
const ok = failures.length === 0
const alreadyReported = !ok && cache.fingerprint === fingerprint && cache.ok === false
writeFileSync(cacheFile, JSON.stringify({ fingerprint, ok, at: new Date().toISOString() }))

if (ok) notify(`verify: ${passed.join(' · ')} passed`)
if (input.stop_hook_active || alreadyReported) {
  notify(`verify: still failing (not blocking again for the same changes):\n${failures.join('\n\n').slice(0, 1500)}`)
}
block(`Verification of your uncommitted changes failed. Fix these before finishing:\n\n${failures.join('\n\n')}`)
