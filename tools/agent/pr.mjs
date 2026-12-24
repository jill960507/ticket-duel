#!/usr/bin/env node
// PR workflow for agents, with the repo's merge gate built in (docs/AGENT_PLAYBOOK.md). Settings: tools/agent/config.json.
// Uses `gh api` (REST), because GraphQL may be unavailable to agents. Output is deliberately short to save tokens.
//   state             the whole repo on one screen: PRs with their next action, issues, deploys
//   open <branch> <title> <body-file> [labels] [--no-review]   draft PR + labels + review request (skip with --no-review until done); prints the number
//   status <n>        one screen: draft, head, review verdict for head, CI, next action, open findings
//   wait <n> [sec]    poll until the head commit has been reviewed (default 600 s), then status
//   ci <n> [sec]      poll until CI of the head has finished (default 300 s), then status
//   reply <n> <comment-id> <body-file>            reply under a review comment
//   rereview <n>      ask Codex to review again
//   ready <n> | draft <n>
//   ship <n> [sec] [--no-deploy]    review passed → ready → wait for CI → merge
//   merge <n> [--no-deploy]         squash-merge into the base branch, only if nextPrAction() says "merge"
//                     --no-deploy: staging waits for a later merge, so several PRs go out in one deploy
//   release           open or update the release PR (base branch → release branch); prints the number
//   merge <n> --release   merge that release PR (deploys production; only after the owner agreed)
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export const CONFIG = JSON.parse(readFileSync(new URL('./config.json', import.meta.url), 'utf8'));
const BASE = CONFIG.baseBranch;
const RELEASE = CONFIG.releaseBranch; // null: no separate production branch

// owner/name from the origin URL (https, ssh, or a proxy URL that ends in owner/name).
export function repoFromUrl(url) {
  const match = /([\w.-]+)\/([\w.-]+?)(?:\.git)?\/?$/.exec(url.trim().replace(/^[^/]*@[^:/]+:/, ''));
  if (!match) throw new Error('origin 不是 GitHub repo 網址');
  return `${match[1]}/${match[2]}`;
}
const REPO_NAME = () => repoFromUrl(execFileSync('git', ['remote', 'get-url', 'origin'], { encoding: 'utf8' }));
let repoPath;
const repo = () => (repoPath ??= 'repos/' + REPO_NAME());
const BOT = 'chatgpt-codex-connector[bot]';
export const CODEX_TIMEOUT_HOURS = 24;

// ---------- rules (pure, unit-tested) ----------

export function hoursBetween(a, b) {
  return (new Date(b) - new Date(a)) / 3_600_000;
}

// Same commit: receipts name only an abbreviated SHA (at least 7 hex digits).
export function sameCommit(sha, head) {
  return Boolean(sha && head) && sha.length >= 7 && (head.startsWith(sha) || sha.startsWith(head));
}

// The Codex verdict { sha, status, findings }. Codex keeps it in a hidden JSON block of its summary comment, and reports
// re-reviews in receipts; only Codex's own comments count. Comments come oldest first, so the latest review of the
// given head wins; without one, the latest review of any commit (callers see from its sha that it is stale).
export function codexState(comments, head) {
  const states = [];
  for (const { user, body = '' } of comments) {
    if (user?.login !== BOT) continue;
    const match = /codex-review-state:v1 (\{.*?\}) -->/s.exec(body);
    if (match) {
      try {
        const review = JSON.parse(match[1]).code_review;
        if (review) states.push({ sha: review.commit_sha ?? null, status: review.status ?? null, findings: review.has_any_findings ?? null });
      } catch { /* ignore a malformed block */ }
      continue;
    }
    const receipt = /codex-review-receipt:v1/.test(body) && /Reviewed commit:\*\*\s*`([0-9a-f]{7,40})`/.exec(body);
    if (receipt) states.push({ sha: receipt[1], status: 'completed', findings: !/Didn't find any major issues/.test(body) });
  }
  return states.filter(state => sameCommit(state.sha, head)).at(-1) ?? states.at(-1) ?? { sha: null, status: null, findings: null };
}

// Codex findings not yet answered by a reply.
export function openFindings(comments) {
  const replied = new Set(comments.filter(c => c.in_reply_to_id).map(c => c.in_reply_to_id));
  return comments.filter(c => c.user?.login === BOT && !c.in_reply_to_id && !replied.has(c.id));
}

// Review asks and Claude verdicts are bound to the full head SHA written in the comment ("審查 commit：<sha>"),
// never to timestamps: a commit's time says nothing about when it was pushed.
const shaLine = sha => new RegExp(`審查 commit：\\s*${sha}\\b`);

// Time of the first `@codex review` request naming this head SHA, or null.
export function reviewAskTime(comments, headSha) {
  const ask = comments.find(c => c.user?.login !== BOT && /^@codex review/m.test(c.body || '') && shaLine(headSha).test(c.body));
  return ask ? ask.created_at : null;
}

// Latest Claude review verdict for this head SHA: 'pass' | 'changes' | null, with its time.
export function claudeVerdict(comments, headSha) {
  let verdict = null;
  for (const c of comments) {
    const body = c.body || '';
    if (c.user?.login === BOT || !/^審查者：claude/m.test(body) || !shaLine(headSha).test(body)) continue;
    verdict = { result: /結論：\s*可合併/.test(body) ? 'pass' : 'changes', at: c.created_at };
  }
  return verdict;
}

// Decide the single next action for a PR. pr: {draft, labels, headSha, author, base}, now: ISO time.
// A Claude verdict counts on a Claude-authored PR only as a substitute review: posted at least
// CODEX_TIMEOUT_HOURS after Codex was asked for this SHA, with no completed Codex review of it.
// carried: a clean Codex review of an earlier commit still covers the head (the head only merged the base branch in; see
// sameChange), computed by the caller. ci: see ciFromRuns, or 'not-needed' when the PR changes only documents.
export function nextPrAction({ pr, comments, reviewComments, ci, now, carried = false, codexReview = CONFIG.codexReview, releaseBranch = RELEASE }) {
  if (releaseBranch && pr.base === releaseBranch) return { action: 'wait-release', why: '發布 PR：負責人同意後用 merge --release' };
  if (pr.labels.includes('needs-human')) return { action: 'wait-human', why: 'PR 有 needs-human，等負責人' };
  const findings = openFindings(reviewComments);
  if (findings.length) return { action: 'fix', why: `${findings.length} 則 Codex 行內意見未回覆`, ids: findings.map(f => f.id) };
  const codex = codexState(comments, pr.headSha);
  const codexDone = sameCommit(codex.sha, pr.headSha) && codex.status === 'completed';
  if (codexDone && codex.findings) return { action: 'fix', why: 'Codex 對最新 commit 有意見' };
  const codexPass = (codexDone && codex.findings === false) || carried;
  const askedAt = reviewAskTime(comments, pr.headSha);
  let claude = claudeVerdict(comments, pr.headSha);
  if (claude && codexReview && pr.author === 'claude' && (codexDone || !askedAt || hoursBetween(askedAt, claude.at) < CODEX_TIMEOUT_HOURS)) claude = null;
  if (claude?.result === 'changes') return { action: 'fix', why: 'Claude 審查結論為需修改' };
  if (!codexPass && claude?.result !== 'pass') {
    if (!codexReview || pr.author !== 'claude') return { action: 'substitute-review', why: '用沒參與實作的全新 Claude 子代理審查' };
    if (!askedAt) return { action: 'request-review', why: '最新 commit 尚未請 Codex 審查（留言需含「審查 commit：<完整 SHA>」）' };
    if (hoursBetween(askedAt, now) >= CODEX_TIMEOUT_HOURS) return { action: 'substitute-review', why: `請審後超過 ${CODEX_TIMEOUT_HOURS} 小時沒有 Codex 審查` };
    return { action: 'wait-review', why: '等 Codex 審查' };
  }
  if (pr.draft) return { action: 'ready', why: '審查通過，轉 Ready 跑 CI' };
  if (ci === 'success') return { action: 'merge', why: '審查通過且 CI 綠燈' };
  if (ci === 'not-needed') return { action: 'merge', why: '審查通過；只改文件，不需要 CI' };
  if (ci === 'failure') return { action: 'fix-ci', why: 'CI 失敗：先轉回草稿再修' };
  return { action: 'wait-ci', why: `CI ${ci || '未開始'}` };
}

// CI result = the latest run of the job that checks this PR (`test` for feature PRs, `release` for release PRs) on the
// head commit; nothing else can stand in for it. A draft's run is 'skipped': the real one starts after `ready`.
export function ciFromRuns(runs, job = 'test') {
  const run = runs.filter(r => r.name === job).sort((a, b) => b.id - a.id)[0];
  if (!run) return null;
  if (run.status !== 'completed') return 'pending';
  return ['success', 'skipped'].includes(run.conclusion) ? run.conclusion : 'failure';
}

// Changes to these paths alone start neither CI nor a staging deploy: the same list as `paths-ignore` in the
// workflows (a unit test compares them).
export const DOC_PATHS = ['docs/**', '.claude/**', '*.md'];
export function docsOnly(paths) {
  const isDoc = path => DOC_PATHS.some(p => p.endsWith('/**') ? path.startsWith(p.slice(0, -2)) : !path.includes('/') && path.endsWith(p.slice(1)));
  return paths.length > 0 && paths.every(isDoc);
}

// ---------- git checks ----------

// A review of an earlier commit still covers the head when the head is exactly what a clean merge of the reviewed commit
// with the base branch it took in gives: same tree, byte for byte (binary files included). Anything else, such as
// conflict edits or a later change, needs a new review. git merge-tree --write-tree needs Git 2.38+.
export function mergedOnly(reviewed, head, baseRef, cwd = process.cwd()) {
  const git = args => execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  const taken = git(['merge-base', baseRef, head]);
  if (git(['merge-base', reviewed, head]) !== reviewed) return false;
  const tree = git(['merge-tree', '--write-tree', taken, reviewed]).split('\n')[0];
  return tree === git(['rev-parse', head + '^{tree}']);
}
// reviewed may be an abbreviated SHA (re-review receipts): fetch the head, which contains it, then resolve it locally.
export function sameChange(reviewed, head, baseRef, cwd = process.cwd()) {
  try {
    execFileSync('git', ['fetch', '-q', 'origin', baseRef, head], { cwd, stdio: 'ignore' });
    const full = execFileSync('git', ['rev-parse', '--verify', '-q', reviewed + '^{commit}'], { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    return mergedOnly(full, head, 'origin/' + baseRef, cwd);
  } catch { return false; }
}

// Only documents changed between two commits of one line of history, so what staging ran at `from` is what `to` runs.
export function docsOnlySince(from, to, cwd = process.cwd()) {
  try {
    execFileSync('git', ['merge-base', '--is-ancestor', from, to], { cwd, stdio: 'ignore' });
    const names = execFileSync('git', ['diff', '--no-renames', '--name-only', '-z', from, to], { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    return docsOnly(names.split('\0').filter(Boolean));
  } catch { return false; }
}

// ---------- GitHub ----------

function gh(path, { method = 'GET', fields = {}, raw = {}, jq } = {}) {
  const args = ['api', path, '-X', method];
  for (const [k, v] of Object.entries(fields)) args.push('-f', `${k}=${v}`);
  for (const [k, v] of Object.entries(raw)) args.push('-F', `${k}=${v}`);
  if (jq) args.push('--jq', jq);
  const out = execFileSync('gh', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
  return jq || !out.trim() ? out.trim() : JSON.parse(out);
}

// Every page of a list endpoint (comments can exceed 100).
function ghAll(path) {
  const out = [];
  for (let page = 1; ; page++) {
    const batch = gh(`${path}${path.includes('?') ? '&' : '?'}per_page=100&page=${page}`);
    out.push(...batch);
    if (batch.length < 100) return out;
  }
}

// A review ask names the full head SHA ("審查 commit：<sha>"), which reviewAskTime looks for.
// Ask only when the work (or a whole batch of fixes) is done: one full pass that lists every needed change at once.
function askReview(n) {
  if (!CONFIG.codexReview) return console.log('codexReview 為 false：改用全新 Claude 子代理審查（docs/AGENT_PLAYBOOK.md）');
  const sha = gh(`${repo()}/pulls/${n}`, { jq: '.head.sha' });
  const body = `@codex review\n\n請一次審完整個 PR，把所有需要修改的地方（含次要問題）在這一輪全部列出；我會一次修完再請你複審，避免來回。\n\n審查 commit：${sha}`;
  return gh(`${repo()}/issues/${n}/comments`, { method: 'POST', fields: { body }, jq: '.id' });
}

// Everything the rules need to know about one PR, with its next action.
function prContext(n) {
  const p = gh(`${repo()}/pulls/${n}`);
  const pr = {
    number: p.number, title: p.title, body: p.body ?? '', draft: p.draft, state: p.merged ? 'merged' : p.state, branch: p.head.ref,
    labels: p.labels.map(l => l.name), headSha: p.head.sha, author: p.head.ref.split('/')[0], base: p.base.ref,
  };
  const comments = ghAll(`${repo()}/issues/${n}/comments`);
  const reviewComments = ghAll(`${repo()}/pulls/${n}/comments`);
  const codex = codexState(comments, pr.headSha);
  // A clean review of an earlier commit counts when the head only merged the base branch in.
  const carried = pr.state === 'open' && !sameCommit(codex.sha, pr.headSha) && codex.status === 'completed' && codex.findings === false
    && sameChange(codex.sha, pr.headSha, pr.base);
  let ci = ciFromRuns(gh(`${repo()}/commits/${pr.headSha}/check-runs?per_page=100`).check_runs, RELEASE && pr.base === RELEASE ? 'release' : 'test');
  if ((!ci || ci === 'skipped') && docsOnly(ghAll(`${repo()}/pulls/${n}/files`).flatMap(f => [f.filename, f.previous_filename].filter(Boolean)))) ci = 'not-needed';
  const next = nextPrAction({ pr, comments, reviewComments, ci, now: new Date().toISOString(), carried });
  return { pr, codex, carried, claude: claudeVerdict(comments, pr.headSha), ci, findings: openFindings(reviewComments), next };
}

const reviewed = ({ pr, codex, carried, claude }) => carried || (!CONFIG.codexReview && Boolean(claude)) || (sameCommit(codex.sha, pr.headSha) && codex.status === 'completed');

function printStatus(c) {
  const { pr, codex } = c;
  const verdict = !CONFIG.codexReview ? `off claude=${c.claude?.result ?? 'none'}`
    : c.carried ? `completed clean (same change as ${codex.sha.slice(0, 7)})`
    : !sameCommit(codex.sha, pr.headSha) ? 'not reviewed for head'
      : `${codex.status}${codex.findings === true ? ' with findings' : codex.findings === false ? ' clean' : ''}`;
  console.log(`#${pr.number} ${pr.state}${pr.draft ? ' draft' : ''}${pr.labels.includes('needs-human') ? ' NEEDS-HUMAN' : ''} head=${pr.headSha.slice(0, 7)} codex=${verdict} ci=${c.ci ?? 'none'} open-findings=${c.findings.length}${pr.state === 'open' ? ` → ${c.next.action}：${c.next.why}` : ''}`);
  for (const f of c.findings) {
    const text = f.body.replace(/<[^>]+>|!\[[^\]]*\]\([^)]*\)|\*\*/g, '').replace(/\s+/g, ' ').trim().slice(0, 400);
    console.log(`  [${f.id}] ${f.path}:${f.line ?? f.original_line} ${text}`);
  }
}

function deployStatus(workflow, branch) {
  if (!workflow) return '未設定';
  let run;
  try { run = gh(`${repo()}/actions/workflows/${workflow}/runs?branch=${branch}&per_page=1`).workflow_runs[0]; } catch { return `查不到 ${workflow}`; }
  if (!run) return '無部署紀錄';
  let line = `${run.conclusion || run.status} @ ${run.head_sha.slice(0, 7)} (${run.created_at})`;
  if (run.conclusion === 'failure') {
    const job = gh(`${run.jobs_url.replace('https://api.github.com/', '')}`).jobs.find(j => j.conclusion === 'failure');
    const step = job?.steps.find(s => s.conclusion === 'failure');
    line += ` 失敗步驟：${step?.name ?? '?'}`;
    try {
      const log = execFileSync('gh', ['api', `${repo()}/actions/jobs/${job.id}/logs`], { encoding: 'utf8', maxBuffer: 64 << 20 });
      // Only explicit error lines; never echo the rest of the log.
      const errs = [...new Set(log.split('\n').map(l => l.replace(/^\S+\s/, '')).filter(l => /^(Error:|##\[error\])/.test(l)))];
      if (errs.length) line += `\n    ${errs.slice(0, 3).join('\n    ')}`;
    } catch { /* logs may be unavailable */ }
  }
  return line;
}

function state() {
  const out = [];
  const prs = gh(`${repo()}/pulls?state=open&per_page=100`).map(p => ({ number: p.number, branch: p.head.ref }));
  out.push(`# 開啟的 PR（${prs.length}）`);
  for (const { number } of prs) {
    const ctx = prContext(number);
    const a = ctx.next;
    out.push(`#${number} ${ctx.pr.draft ? '草稿' : 'Ready'} ${ctx.pr.branch} [${ctx.pr.labels.join(',')}] CI=${ctx.ci ?? '-'} → ${a.action}：${a.why}${a.ids ? ' ids=' + a.ids.join(',') : ''}`);
  }
  const issues = ghAll(`${repo()}/issues?state=open`).filter(i => !i.pull_request)
    .map(i => ({ number: i.number, title: i.title, labels: i.labels.map(l => l.name) }));
  out.push(`\n# 開啟的 issue（${issues.length}）`);
  for (const i of issues) out.push(`#${i.number} [${i.labels.join(',')}] ${i.title}`);
  const ready = issues.filter(i => i.labels.includes('status:ready'));
  out.push(`status:ready：${ready.map(i => '#' + i.number).join(' ') || '無'}`);

  out.push(`\n# 測試區部署（${BASE}）：${deployStatus(CONFIG.stagingWorkflow, BASE)}`);
  if (RELEASE) out.push(`# 正式區部署（${RELEASE}）：${deployStatus(CONFIG.productionWorkflow, RELEASE)}`);
  console.log(out.join('\n'));
}

function fail(message) {
  console.error(message);
  process.exit(1);
}

// GitHub starts no push workflow for a commit whose message has [skip ci], so staging keeps its current version.
export function mergeFields(pr, method, deploy = true) {
  return { merge_method: method, commit_title: `${pr.title} (#${pr.number})`, sha: pr.headSha,
    ...(deploy ? {} : { commit_message: '[skip ci] Staging is deployed with a later merge.' }) };
}

function mergePr(pr, method, deploy) {
  gh(`${repo()}/pulls/${pr.number}/merge`, { method: 'PUT', fields: mergeFields(pr, method, deploy) });
}

// Staging has run the version at `head`: that commit was deployed, or the latest staging deploy succeeded and only
// documents (which start no deploy) changed since.
function onStaging(head) {
  if (!CONFIG.stagingWorkflow) return false;
  const runs = query => gh(`${repo()}/actions/workflows/${CONFIG.stagingWorkflow}/runs?${query}`).workflow_runs;
  if (runs(`head_sha=${head}&per_page=20`).some(run => run.head_sha === head && run.conclusion === 'success')) return true;
  const latest = runs(`branch=${BASE}&per_page=1`)[0];
  execFileSync('git', ['fetch', '-q', 'origin', BASE]);
  return latest?.conclusion === 'success' && docsOnlySince(latest.head_sha, head);
}

// Release: only base branch → release branch, its check green; a merge commit keeps both on one history.
function mergeRelease({ pr, ci }) {
  const blockers = [pr.branch !== BASE && `only ${BASE} may be merged into ${RELEASE}`, pr.labels.includes('needs-human') && 'labelled needs-human', pr.draft && 'still a draft',
    !['success', 'not-needed'].includes(ci) && `release check not green (${ci ?? 'none'})`, !onStaging(pr.headSha) && `staging has not deployed ${pr.headSha.slice(0, 7)} successfully`].filter(Boolean);
  if (blockers.length) fail('not released: ' + blockers.join('; '));
  mergePr(pr, 'merge');
  console.log(`released #${pr.number}`);
}

function merge(n, { release = false, deploy = true } = {}) {
  if (release && !deploy) fail('not released: --no-deploy is only for feature PRs');
  const c = prContext(n);
  if (c.pr.state !== 'open') fail(`not merged: #${n} is already ${c.pr.state}`);
  if (RELEASE && c.pr.base === RELEASE) return release ? mergeRelease(c) : fail(`not merged: #${n} releases to production; after the owner agreed, use \`merge ${n} --release\``);
  if (release) fail(`not released: PR base is ${c.pr.base}`);
  if (c.pr.base !== BASE) fail(`not merged: PR base is ${c.pr.base}; feature PRs go to ${BASE}`);
  if (c.next.action !== 'merge') fail(`not merged: ${c.next.why}`);
  mergePr(c.pr, 'squash', deploy);
  for (const [, issue] of c.pr.body.matchAll(/Closes #(\d+)/g)) {
    try { gh(`${repo()}/issues/${issue}/labels/status:in-progress`, { method: 'DELETE' }); } catch { /* label already gone */ }
  }
  console.log(`merged #${n}${deploy ? '' : ' (staging not deployed; the next merge without --no-deploy deploys everything)'}`);
}

// The ccr endpoints exist only in Claude cloud sessions; elsewhere use the ordinary gh command.
function setDraft(n, draft) {
  try { gh(`${repo()}/pulls/${n}/ccr/${draft ? 'convert_to_draft' : 'ready_for_review'}`, { method: 'POST' }); }
  catch { execFileSync('gh', ['pr', 'ready', String(n), '--repo', REPO_NAME(), ...(draft ? ['--undo'] : [])], { stdio: ['ignore', 'ignore', 'inherit'] }); }
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function poll(n, done, every, seconds) {
  const deadline = Date.now() + Number(seconds) * 1000;
  let c = prContext(n);
  while (!done(c) && Date.now() < deadline) { await sleep(every * 1000); c = prContext(n); }
  return c;
}

async function main([command, ...args]) {
  const n = args[0];
  switch (command) {
    case 'open': {
      // --no-review: open while work continues; ask with `rereview` once it is done.
      const noReview = args.includes('--no-review');
      const [branch, title, bodyFile, labels = ''] = args.filter(arg => arg !== '--no-review');
      // Feature work always goes to the base branch; the release branch only receives release PRs.
      const number = gh(`${repo()}/pulls`, { method: 'POST', fields: { title, head: branch, base: BASE }, raw: { body: '@' + bodyFile, draft: 'true' }, jq: '.number' });
      for (const label of labels.split(',').filter(Boolean)) gh(`${repo()}/issues/${number}/labels`, { method: 'POST', fields: { 'labels[]': label } });
      if (!noReview) askReview(number);
      return console.log(number);
    }
    case 'state': return state();
    case 'status': return printStatus(prContext(n));
    case 'ci': return printStatus(await poll(n, c => ['success', 'failure', 'not-needed'].includes(c.ci), 15, args[1] ?? 300));
    case 'wait': return printStatus(await poll(n, reviewed, 20, args[1] ?? 600));
    case 'reply': return gh(`${repo()}/pulls/${n}/comments/${args[1]}/replies`, { method: 'POST', raw: { body: '@' + args[2] }, jq: '.id' });
    case 'rereview': return askReview(n);
    case 'ship': {
      // Review passed on the head → mark ready → wait for CI → merge through the gate. One command, one CI run.
      const { pr, next } = prContext(n);
      if (pr.state !== 'open') fail(`not shipped: #${n} is already ${pr.state}`);
      if (!['ready', 'wait-ci', 'merge'].includes(next.action)) fail(`not shipped: ${next.why}`);
      if (next.action === 'ready') setDraft(n, false);
      await main(['ci', n, args.slice(1).find(arg => /^\d+$/.test(arg)) ?? '300']);
      return merge(n, { deploy: !args.includes('--no-deploy') });
    }
    case 'ready': return setDraft(n, false);
    case 'draft': return setDraft(n, true);
    case 'release': {
      // Opens (or updates) the release PR, listing what it adds. Merged with `merge <n> --release`, as a merge commit.
      if (!RELEASE) fail('config.json 沒有設定 releaseBranch，這個專案沒有發布 PR');
      execFileSync('git', ['fetch', '-q', 'origin', BASE, RELEASE]);
      const lines = execFileSync('git', ['log', '--first-parent', '--format=- %s', `origin/${RELEASE}..origin/${BASE}`], { encoding: 'utf8' }).trim();
      if (!lines) return console.log(`${BASE} 與 ${RELEASE} 相同，沒有要發布的內容`);
      const open = gh(`${repo()}/pulls?state=open&base=${RELEASE}&head=${REPO_NAME().split('/')[0]}:${BASE}`);
      const today = new Intl.DateTimeFormat('en-CA', { timeZone: CONFIG.timeZone }).format(new Date());
      const body = `## 發布到正式區\n\n以下內容已合併到 ${BASE}：\n\n${lines}\n\n合併前工具會確認測試區已成功部署同一版本；合併後自動部署正式區。`;
      if (open.length) {
        gh(`${repo()}/pulls/${open[0].number}`, { method: 'PATCH', fields: { body } });
        return console.log(open[0].number);
      }
      const number = gh(`${repo()}/pulls`, { method: 'POST', fields: { title: `發布 ${today}`, head: BASE, base: RELEASE, body }, jq: '.number' });
      gh(`${repo()}/issues/${number}/labels`, { method: 'POST', fields: { 'labels[]': 'type:release' } });
      return console.log(number);
    }
    case 'merge': return merge(n, { release: args.includes('--release'), deploy: !args.includes('--no-deploy') });
    default:
      fail(readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\nimport ')[0].split('\n').slice(1).join('\n'));
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main(process.argv.slice(2));
