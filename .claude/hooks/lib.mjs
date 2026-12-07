// Shared helpers for the Claude Code hooks in this folder (see .claude/settings.json and CLAUDE.md "Hooks").
import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
export const BACKEND = path.join(ROOT, 'backend')
export const FRONTEND = path.join(ROOT, 'frontend')

/** The hook payload Claude Code sends on stdin (JSON). */
export async function readInput() {
  let raw = ''
  for await (const chunk of process.stdin) raw += chunk
  try {
    return JSON.parse(raw || '{}')
  } catch {
    return {}
  }
}

/** Repository-relative POSIX path, or null when the file is outside the repository. */
export function relPath(file) {
  if (!file) return null
  const r = path.relative(ROOT, path.resolve(file))
  if (!r || r.startsWith('..') || path.isAbsolute(r)) return null
  return r.split(path.sep).join('/')
}

/** The backend virtualenv's Python (Windows or POSIX layout), or null. */
export function backendPython() {
  for (const p of [path.join(BACKEND, '.venv', 'Scripts', 'python.exe'), path.join(BACKEND, '.venv', 'bin', 'python')]) {
    if (existsSync(p)) return p
  }
  return null
}

/** The project's TypeScript compiler entry point (run with node, so no shell or .cmd shim is needed). */
export function tscEntry() {
  const p = path.join(FRONTEND, 'node_modules', 'typescript', 'bin', 'tsc')
  return existsSync(p) ? p : null
}

export function run(cmd, args, { cwd = ROOT, timeoutMs = 300_000, env } = {}) {
  const r = spawnSync(cmd, args, { cwd, encoding: 'utf8', timeout: timeoutMs, env: { ...process.env, ...env }, maxBuffer: 32 * 1024 * 1024 })
  const out = `${r.stdout ?? ''}${r.stderr ?? ''}`.trim()
  return { code: r.status ?? (r.error ? 127 : 1), out, timedOut: r.error?.code === 'ETIMEDOUT' }
}

export function tail(text, max = 3500) {
  return text.length > max ? `...(truncated)\n${text.slice(-max)}` : text
}

/** Exit code 2 = block; stderr is shown to Claude. */
export function block(message) {
  process.stderr.write(`${message.trim()}\n`)
  process.exit(2)
}

/** A message for the user (not a block). */
export function notify(message) {
  process.stdout.write(JSON.stringify({ systemMessage: message }))
  process.exit(0)
}
