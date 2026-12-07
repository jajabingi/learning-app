// PreToolUse (Bash): guards git commands Claude runs. Blocks (exit 2, reason shown to Claude):
//   - commits that would include secrets, .env files, local databases, uploads or build artifacts
//     (same rules as the git pre-commit hook and CI: scripts/check-secrets.mjs)
//   - skipping hooks (--no-verify, overriding core.hooksPath)
//   - pushing to main/master directly, and force-pushing to them: changes reach main through a pull request
import { checkPaths, pendingPaths, stagedPaths } from '../../scripts/check-secrets.mjs'
import { ROOT, block, readInput, run } from './lib.mjs'

const input = await readInput()
const cmd = String(input.tool_input?.command ?? '')
if (!/\bgit\b/.test(cmd)) process.exit(0)

const GIT = String.raw`\bgit\b(?:\s+(?:-C\s+\S+|-c\s+\S+|--\S+))*\s+`
const isCommit = new RegExp(`${GIT}commit\\b`).test(cmd)
const isPush = new RegExp(`${GIT}push\\b`).test(cmd)

if ((isCommit || isPush) && (/--no-verify\b/.test(cmd) || /core\.hooksPath=/.test(cmd))) {
  block('Blocked: git hooks must not be skipped (--no-verify / core.hooksPath override). Fix what the hook reports instead.')
}

if (isPush) {
  const PROTECTED = /^(?:refs\/heads\/)?(main|master)$/
  const segment = cmd.slice(cmd.search(new RegExp(`${GIT}push\\b`))).split(/&&|\|\||;|\|/)[0]
  const args = segment.trim().split(/\s+/).slice(1)
  const pushIdx = args.indexOf('push')
  const positional = args.slice(pushIdx + 1).filter((a) => !a.startsWith('-'))
  const refspecs = positional.slice(1) // first positional is the remote
  const force = /\s(?:-f|--force(?:-with-lease)?(?:=\S+)?)\b/.test(segment) || refspecs.some((r) => r.startsWith('+'))
  const current = () => run('git', ['rev-parse', '--abbrev-ref', 'HEAD'], { cwd: ROOT }).out
  let targets = refspecs.map((r) => r.replace(/^\+/, '').split(':').pop())
  if (!targets.length) targets = [current()]
  targets = targets.map((t) => (t === 'HEAD' || t === '@' ? current() : t))
  const hit = targets.find((t) => PROTECTED.test(t))
  if (hit) {
    block(`Blocked: ${force ? 'force-pushing' : 'pushing'} directly to ${hit}. Push a feature branch (feat/..., fix/..., chore/...) and open a pull request; main only changes through reviewed, green PRs.`)
  }
}

if (isCommit) {
  const broad = /\bgit\b[^;&|]*\badd\b/.test(cmd) || new RegExp(`${GIT}commit\\b[^;&|]*\\s-(?:[a-zA-Z]*a[a-zA-Z]*)\\b|--all\\b`).test(cmd)
  let paths
  try {
    paths = new Set(stagedPaths(ROOT))
    if (broad) for (const p of pendingPaths(ROOT)) paths.add(p)
  } catch {
    process.exit(0) // not a git checkout (or git unavailable): nothing to guard
  }
  const findings = checkPaths(ROOT, [...paths])
  if (findings.length) {
    block(`Blocked: this commit would include files that must not be committed:\n${findings.map((f) => `  - ${f}`).join('\n')}\n` +
      'Unstage them (git restore --staged <file>), keep secrets in .env (git-ignored), or mark a documented fake value with "check-secrets: allow".')
  }
}
