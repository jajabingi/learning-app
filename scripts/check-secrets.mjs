#!/usr/bin/env node
// Blocks secrets and local artifacts from entering git. One implementation, three callers:
//   git pre-commit hook   node scripts/check-secrets.mjs --staged      (.githooks/pre-commit)
//   CI                    node scripts/check-secrets.mjs --all         (every tracked file)
//   Claude Code hook      import { checkPaths } from this module       (.claude/hooks/guard-git.mjs)
// A line containing "check-secrets: allow" is skipped (use for documented, fake example values only).
// Exit codes: 0 clean, 1 findings, 2 usage/git error.
import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const MAX_FILE_BYTES = 5 * 1024 * 1024 // larger files belong in object storage, not git
const MAX_SCAN_BYTES = 2 * 1024 * 1024

// Paths that must never be committed (POSIX-style, relative to the repository root).
export const FORBIDDEN_PATHS = [
  [/(^|\/)\.env$/, 'environment file (.env) - keep secrets out of git; document variables in .env.example'],
  [/(^|\/)\.env\.(?!example$)[^/]+$/, 'environment file (.env.*) - only .env.example may be committed'],
  [/\.(db|sqlite|sqlite3|db-journal)$/i, 'local database file'],
  [/^backend\/uploads\//, 'user uploads (local storage)'],
  [/\.(pem|key|p12|pfx|jks)$/i, 'private key / certificate store'],
  [/(^|\/)id_(rsa|dsa|ecdsa|ed25519)$/, 'SSH private key'],
  [/\.tsbuildinfo$/, 'TypeScript build cache'],
  [/(^|\/)node_modules\//, 'installed dependencies'],
  [/^frontend\/dist\//, 'frontend build output'],
  [/^\.claude\/settings\.local\.json$/, 'personal Claude Code settings (keep local)'],
]

// High-confidence secret formats. Keep these specific: false positives train people to bypass the check.
export const SECRET_PATTERNS = [
  [/sk-ant-[A-Za-z0-9_-]{20,}/, 'Anthropic API key'],
  [/\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{40,}/, 'OpenAI-style API key'],
  [/\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/, 'AWS access key id'],
  [/aws_secret_access_key\s*[:=]\s*["']?[A-Za-z0-9/+=]{40}\b/i, 'AWS secret access key'],
  [/-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----/, 'private key block'],
  [/\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b/, 'GitHub token'],
  [/\bgithub_pat_[A-Za-z0-9_]{50,}\b/, 'GitHub fine-grained token'],
  [/\bGOCSPX-[A-Za-z0-9_-]{20,}/, 'Google OAuth client secret'],
  [/\bxox[abprs]-[A-Za-z0-9-]{10,}/, 'Slack token'],
  [/\b[rs]k_live_[A-Za-z0-9]{20,}/, 'Stripe live key'],
]

// dotenv-style assignments of known secret variables with a real-looking value.
const SECRET_VARS = /^\s*(?:export\s+)?(ANTHROPIC_API_KEY|OPENAI_API_KEY|SECRET_KEY|GOOGLE_CLIENT_SECRET|SMTP_PASSWORD|POSTGRES_PASSWORD|BOOTSTRAP_ADMIN_PASSWORD|AWS_SECRET_ACCESS_KEY|DATABASE_URL)\s*=\s*(\S+)/
const PLACEHOLDER = /^(["']?)(|\.\.\.|change-?me|changeme|xxx+|your[-_].*|example.*|test.*|dummy.*|placeholder.*|ci-only.*|sqlite:.*|\$.*|<.*>?)\1$/i
const ALLOW_MARK = 'check-secrets: allow'

const toPosix = (p) => p.split(path.sep).join('/')

function git(args, cwd) {
  return execFileSync('git', args, { cwd, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] })
}

export function repoRoot(cwd = process.cwd()) {
  return git(['rev-parse', '--show-toplevel'], cwd).trim()
}

function looksBinary(buf) {
  return buf.subarray(0, 8000).includes(0)
}

/** Scan text for secrets. Returns [{line, reason}]. */
export function scanText(text) {
  const out = []
  const lines = text.split(/\r?\n/)
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (line.includes(ALLOW_MARK)) continue
    for (const [re, reason] of SECRET_PATTERNS) {
      if (re.test(line)) out.push({ line: i + 1, reason })
    }
    const m = SECRET_VARS.exec(line)
    if (m && !PLACEHOLDER.test(m[2])) out.push({ line: i + 1, reason: `${m[1]} assigned a literal value` })
  }
  return out
}

/** Check repository-relative paths (and their working-tree content). Returns a list of human-readable findings. */
export function checkPaths(root, relPaths, { readContent = (rel) => readWorkingFile(root, rel) } = {}) {
  const findings = []
  for (const raw of relPaths) {
    const rel = toPosix(raw)
    const bad = FORBIDDEN_PATHS.find(([re]) => re.test(rel))
    if (bad) {
      findings.push(`${rel}: ${bad[1]}`)
      continue
    }
    const buf = readContent(rel)
    if (!buf) continue
    if (buf.length > MAX_FILE_BYTES) {
      findings.push(`${rel}: ${(buf.length / 1048576).toFixed(1)} MB is over the 5 MB limit (use object storage or Git LFS)`)
      continue
    }
    if (buf.length > MAX_SCAN_BYTES || looksBinary(buf)) continue
    for (const f of scanText(buf.toString('utf8'))) findings.push(`${rel}:${f.line}: possible ${f.reason}`)
  }
  return findings
}

function readWorkingFile(root, rel) {
  const p = path.join(root, rel)
  try {
    if (!existsSync(p) || !statSync(p).isFile()) return null
    return readFileSync(p)
  } catch {
    return null
  }
}

function readStagedFile(root, rel) {
  try {
    return execFileSync('git', ['show', `:${rel}`], { cwd: root, maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'ignore'] })
  } catch {
    return null
  }
}

export function stagedPaths(root) {
  return git(['diff', '--cached', '--name-only', '--diff-filter=ACMR', '-z'], root).split('\0').filter(Boolean)
}

/** Files a broad `git add` / `git commit -a` would stage: modified tracked files plus untracked, non-ignored files. */
export function pendingPaths(root) {
  const out = git(['status', '--porcelain=v1', '-z', '--untracked-files=all'], root).split('\0').filter(Boolean)
  const paths = []
  for (let i = 0; i < out.length; i++) {
    const entry = out[i]
    const status = entry.slice(0, 2)
    if (status[0] === 'R' || status[0] === 'C') i++ // rename/copy: next field is the source path
    if (status.includes('D')) continue // deleting a file never leaks it
    paths.push(entry.slice(3))
  }
  return paths.filter((p) => !p.endsWith('/'))
}

export function trackedPaths(root) {
  return git(['ls-files', '-z'], root).split('\0').filter(Boolean)
}

function report(findings, context) {
  if (!findings.length) return 0
  console.error(`check-secrets: blocked ${context}:`)
  for (const f of findings) console.error(`  - ${f}`)
  console.error('Remove the file from the commit (git restore --staged <file>), move secrets to .env / a secrets manager,')
  console.error(`or, for a documented fake value, add the comment "${ALLOW_MARK}" on that line.`)
  return 1
}

function main(argv) {
  const mode = argv[0] ?? '--staged'
  let root
  try {
    root = repoRoot()
  } catch {
    console.error('check-secrets: not inside a git repository')
    return 2
  }
  if (mode === '--staged') return report(checkPaths(root, stagedPaths(root), { readContent: (rel) => readStagedFile(root, rel) }), 'this commit')
  if (mode === '--all') return report(checkPaths(root, trackedPaths(root)), 'tracked files')
  console.error('usage: check-secrets.mjs [--staged | --all]')
  return 2
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exit(main(process.argv.slice(2)))
}
