// PostToolUse (Edit|Write|MultiEdit): fast, per-file checks right after Claude changes a file.
//   backend/**/*.py  -> ruff (project config in backend/pyproject.toml)
//   *.json           -> must parse (a broken .claude/settings.json silently disables every hook)
// Slower checks (tests, TypeScript) run once per turn in verify-on-stop.mjs.
import { readFileSync } from 'node:fs'
import { BACKEND, backendPython, block, readInput, relPath, run, tail } from './lib.mjs'

const input = await readInput()
const file = input.tool_input?.file_path ?? input.tool_response?.filePath
const rel = relPath(file)
if (!rel) process.exit(0)

const problems = []

if (rel.endsWith('.json') && !/(^|\/)tsconfig[^/]*\.json$/.test(rel)) { // tsconfig files are JSONC
  try {
    JSON.parse(readFileSync(file, 'utf8'))
  } catch (e) {
    problems.push(`${rel} is not valid JSON: ${e.message}`)
  }
}

if (rel.startsWith('backend/') && rel.endsWith('.py')) {
  const py = backendPython()
  if (py) {
    const r = run(py, ['-m', 'ruff', 'check', '--force-exclude', '--output-format', 'concise', file], { cwd: BACKEND, timeoutMs: 60_000 })
    if (/No module named ruff/.test(r.out)) {
      process.stdout.write('ruff is not installed in backend/.venv: run `pip install -r requirements-dev.txt` to enable lint-on-edit.\n')
    } else if (r.code !== 0) {
      problems.push(`ruff found problems in ${rel} (fix them; \`ruff check --fix\` handles the [*] ones):\n${tail(r.out)}`)
    }
  }
}

if (problems.length) block(problems.join('\n\n'))
