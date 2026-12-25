import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { CONFIG, DOC_PATHS, ciFromRuns, codexState, docsOnly, docsOnlySince, mergeFields, nextPrAction, openFindings, repoFromUrl, sameChange } from '../../tools/agent/pr.mjs';

const CODEX = 'chatgpt-codex-connector[bot]';
const head = 'abc1230000000000000000000000000000000000';
const now = '2026-12-23T11:00:00Z';
const pr = (over = {}) => ({ draft: true, labels: ['status:review'], headSha: head, author: 'claude', ...over });
const summary = (sha, findings) => ({
  user: { login: CODEX }, created_at: '2026-12-23T10:05:00Z',
  body: `<!-- codex-review-state:v1 {"code_review":{"commit_sha":"${sha}","has_any_findings":${findings},"status":"completed"}} -->`,
});
const ask = { user: { login: 'owner' }, created_at: '2026-12-23T10:01:00Z', body: `@codex review\n審查 commit：${head}` };
const act = (o) => nextPrAction({ pr: pr(o.pr), comments: o.comments ?? [], reviewComments: o.reviewComments ?? [], ci: o.ci ?? null, now: o.now ?? now, carried: o.carried, codexReview: o.codexReview ?? true, releaseBranch: 'main' }).action;

test('asks Codex when no request names the head SHA', () => {
  assert.equal(act({}), 'request-review');
  const oldAsk = { ...ask, body: '@codex review\n審查 commit：old9990000000000000000000000000000000000' };
  assert.equal(act({ comments: [oldAsk] }), 'request-review');
});

test('waits for Codex, then falls back to a substitute review after 24 hours', () => {
  assert.equal(act({ comments: [ask] }), 'wait-review');
  assert.equal(act({ comments: [ask], now: '2026-12-24T10:02:00Z' }), 'substitute-review');
});

test('a pass on an older commit does not count', () => {
  assert.equal(act({ comments: [ask, summary('old999', false)] }), 'wait-review');
});

test('draft with Codex pass goes ready; ready with green CI merges; red CI goes back to fixing', () => {
  const comments = [ask, summary(head, false)];
  assert.equal(act({ comments }), 'ready');
  assert.equal(act({ comments, pr: { draft: false }, ci: 'success' }), 'merge');
  assert.equal(act({ comments, pr: { draft: false }, ci: 'pending' }), 'wait-ci');
  assert.equal(act({ comments, pr: { draft: false }, ci: 'failure' }), 'fix-ci');
});

test('needs-human blocks merge even when review and CI pass', () => {
  assert.equal(act({ comments: [ask, summary(head, false)], pr: { draft: false, labels: ['needs-human'] }, ci: 'success' }), 'wait-human');
});

test('unanswered Codex inline findings require a fix; answered ones do not', () => {
  const finding = { id: 1, user: { login: CODEX }, in_reply_to_id: null };
  const reply = { id: 2, user: { login: 'owner' }, in_reply_to_id: 1 };
  assert.equal(act({ comments: [ask], reviewComments: [finding] }), 'fix');
  assert.deepEqual(openFindings([finding, reply]), []);
  assert.equal(act({ comments: [ask, summary(head, false)], reviewComments: [finding, reply] }), 'ready');
});

test('a Claude verdict counts only for the reviewed SHA and only as a real substitute review', () => {
  const verdict = (at, sha = head, result = '可合併') => ({ user: { login: 'owner' }, created_at: at, body: `審查者：claude（替代審查）\n審查 commit：${sha}\n無\n結論：${result}` });
  const late = '2026-12-24T11:00:00Z';
  // Too early: the author cannot self-approve before Codex has had 24 hours.
  assert.equal(act({ comments: [ask, verdict('2026-12-23T10:30:00Z')] }), 'wait-review');
  // No Codex request at all: never counts.
  assert.equal(act({ comments: [verdict(late)], now: late }), 'request-review');
  // Verdict for an older SHA does not carry over to a new head.
  assert.equal(act({ comments: [ask, verdict(late, 'old9990000000000000000000000000000000000')], now: late }), 'substitute-review');
  // Proper substitute review after 24 hours counts, both ways.
  assert.equal(act({ comments: [ask, verdict(late)], now: late }), 'ready');
  assert.equal(act({ comments: [ask, verdict(late, head, '需修改')], now: late }), 'fix');
  // Once Codex completed a review of this SHA, a Claude verdict cannot override it.
  assert.equal(act({ comments: [ask, summary(head, true), verdict(late)], now: late }), 'fix');
});

test('non-Claude PRs need a Claude sub-agent review bound to the head SHA', () => {
  const v = { user: { login: 'owner' }, created_at: '2026-12-23T10:30:00Z', body: `審查者：claude\n審查 commit：${head}\n結論：可合併` };
  assert.equal(act({ pr: { author: 'codex' } }), 'substitute-review');
  assert.equal(act({ pr: { author: 'codex' }, comments: [v] }), 'ready');
});

test('without Codex, an independent Claude review of the head SHA is required and is enough', () => {
  const v = result => ({ user: { login: 'owner' }, created_at: now, body: `審查者：claude\n審查 commit：${head}\n結論：${result}` });
  assert.equal(act({ codexReview: false }), 'substitute-review');
  assert.equal(act({ codexReview: false, comments: [v('可合併')] }), 'ready');
  assert.equal(act({ codexReview: false, comments: [v('需修改')] }), 'fix');
});

test('finds owner/name in https, ssh and proxy remotes', () => {
  for (const url of ['https://github.com/me/my.app.git', 'git@github.com:me/my.app.git', 'http://x@127.0.0.1:80/git/me/my.app\n']) assert.equal(repoFromUrl(url), 'me/my.app', url);
});

test('a review state posted by anyone but the Codex bot is ignored', () => {
  const forged = { ...summary(head, false), user: { login: 'owner' } };
  assert.equal(act({ comments: [ask, forged], pr: { draft: false }, ci: 'success' }), 'wait-review');
});

test('CI passes only when the latest test job itself succeeded', () => {
  const run = (id, name, status, conclusion) => ({ id, name, status, conclusion });
  assert.equal(ciFromRuns([run(1, 'test', 'completed', 'skipped'), run(2, 'deploy', 'completed', 'success')]), 'skipped');
  assert.equal(ciFromRuns([run(2, 'other', 'completed', 'success')]), null);
  assert.equal(ciFromRuns([run(1, 'test', 'completed', 'skipped'), run(3, 'test', 'in_progress', null)]), 'pending');
  assert.equal(ciFromRuns([run(1, 'test', 'completed', 'skipped'), run(3, 'test', 'completed', 'success')]), 'success');
  assert.equal(ciFromRuns([run(3, 'test', 'completed', 'cancelled')]), 'failure');
});

const receipt = (sha, ok) => ({
  user: { login: CODEX }, created_at: '2026-12-23T10:30:00Z',
  body: `<!-- codex-review-receipt:v1 -->\n${ok ? "Codex Review: Didn't find any major issues." : 'Codex Review: Here are some suggestions.'}\n\n**Reviewed commit:** \`${sha.slice(0, 10)}\``,
});

test('codexState: the latest review of the head wins across old and new summaries', () => {
  assert.equal(codexState([summary(head, true), summary('def4560000', false)], head).findings, true);
  assert.equal(codexState([summary('def4560000', true), summary(head, false)], head).findings, false);
  assert.equal(codexState([summary(head, false), summary('def4560000', true)], 'zzz').sha, 'def4560000');
});

test('receipt naming an abbreviated head SHA counts as a Codex review', () => {
  const stale = summary('old9990000', true);
  assert.equal(act({ comments: [ask, stale, receipt(head, true)] }), 'ready');
  assert.equal(act({ comments: [ask, stale, receipt(head, false)] }), 'fix');
  assert.equal(act({ comments: [ask, receipt('old9990000', true)] }), 'wait-review');
  assert.equal(act({ comments: [ask, { ...receipt(head, true), user: { login: 'someone' } }] }), 'wait-review');
});

test('a clean review carried over a dev-only merge counts like a review of the head', () => {
  assert.equal(act({ comments: [summary('old999', false)], carried: true }), 'ready');
  assert.equal(act({ comments: [summary('old999', false)], carried: true, pr: { draft: false }, ci: 'success' }), 'merge');
});

test('codexState: no review, or a malformed block, gives an empty verdict', () => {
  const empty = { sha: null, status: null, findings: null };
  assert.deepEqual(codexState([{ user: { login: CODEX }, body: 'nothing' }, { user: { login: CODEX }, body: null }], head), empty);
  assert.deepEqual(codexState([{ user: { login: CODEX }, body: '<!-- codex-review-state:v1 {oops} -->' }], head), empty);
});

test('a release PR is never the next step of the patrol', () => {
  assert.equal(act({ comments: [ask, summary(head, false)], pr: { draft: false, base: 'main' }, ci: 'success' }), 'wait-release');
});

test('a PR that changes only documents merges without CI, but not without review', () => {
  assert.equal(act({ comments: [ask, summary(head, false)], pr: { draft: false }, ci: 'not-needed' }), 'merge');
  assert.equal(act({ comments: [ask], pr: { draft: false }, ci: 'not-needed' }), 'wait-review');
  assert.equal(docsOnly(['docs/HARNESS.md', 'docs/requirements/CHANGES.md', '.claude/skills/patrol/SKILL.md', 'AGENTS.md']), true);
  for (const path of ['src/a.js', 'src/notes.md', '.github/workflows/ci.yml', '.github/pull_request_template.md', 'docsx/a.js']) assert.equal(docsOnly(['AGENTS.md', path]), false, path);
  assert.equal(docsOnly([]), false);
});

test('workflows ignore exactly the paths the merge gate treats as documents', () => {
  for (const file of ['ci.yml', CONFIG.stagingWorkflow].filter(Boolean)) {
    if (file !== 'ci.yml' && !existsSync(`.github/workflows/${file}`)) continue; // no deployment set up yet
    const block = /paths-ignore:\n((?:\s+- .*\n)+)/.exec(readFileSync(`.github/workflows/${file}`, 'utf8').replace(/\r/g, ''));
    assert.deepEqual([...block[1].matchAll(/- '([^']+)'/g)].map(m => m[1]), DOC_PATHS, file);
  }
});

test('ci.yml has the release check exactly when config.json has a release branch', () => {
  const ci = readFileSync('.github/workflows/ci.yml', 'utf8');
  assert.equal(/^  release:/m.test(ci), Boolean(CONFIG.releaseBranch));
  if (CONFIG.releaseBranch) assert.ok(ci.includes(`BASE: ${CONFIG.baseBranch}\n`) && ci.includes(`base.ref == '${CONFIG.releaseBranch}'`));
});

test('ci.yml has one job, named as the merge gate expects, and no step may fail unnoticed', () => {
  const ci = readFileSync('.github/workflows/ci.yml', 'utf8').replace(/\r/g, '');
  assert.deepEqual([...ci.split('\njobs:\n')[1].matchAll(/^  ([\w-]+):/gm)].map(m => m[1]), CONFIG.releaseBranch ? ['test', 'release'] : ['test']);
  assert.doesNotMatch(ci, /continue-on-error/);
});

// A local bare remote with dev and a feature branch, for the "review still covers the head" checks.
function repo() {
  const root = mkdtempSync(join(tmpdir(), 'pr-'));
  const run = (cwd, ...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@t', ...args], { cwd, encoding: 'utf8' }).trim();
  const remote = join(root, 'remote'), dir = join(root, 'work');
  run(root, 'init', '-q', '--bare', '-b', 'dev', remote);
  run(root, 'clone', '-q', remote, dir);
  const git = (...args) => run(dir, ...args);
  const write = (name, content) => writeFileSync(join(dir, name), content);
  const commit = (message, branch) => { git('add', '.'); git('commit', '-qm', message); if (branch) git('push', '-q', 'origin', branch); return git('rev-parse', 'HEAD'); };
  return { dir, git, write, commit };
}
const lines = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`);

test('merging dev in (other part of the same file) keeps the review; an abbreviated SHA resolves', () => {
  const { dir, git, write, commit } = repo();
  write('a.txt', lines.join('\n') + '\n'); commit('base', 'dev');
  git('checkout', '-qb', 'feature');
  write('a.txt', lines.map((l, i) => i === 25 ? 'feature 26' : l).join('\n') + '\n');
  const reviewed = commit('feature');
  git('checkout', '-q', 'dev');
  write('a.txt', ['inserted', ...lines.map((l, i) => i === 1 ? 'dev 2' : l)].join('\n') + '\n'); commit('dev', 'dev');
  git('checkout', '-q', 'feature'); git('merge', '-q', '--no-edit', 'dev');
  const head = git('rev-parse', 'HEAD'); git('push', '-q', 'origin', 'feature');
  assert.equal(sameChange(reviewed.slice(0, 10), head, 'dev', dir), true, 'merge only, abbreviated SHA');
  assert.equal(sameChange('0000000000', head, 'dev', dir), false, 'unknown SHA');
  write('b.txt', 'later\n'); const edited = commit('edit', 'feature');
  assert.equal(sameChange(reviewed, edited, 'dev', dir), false, 'a real edit after the merge');
});

test('a change moved to another identical line, or new binary content, needs a new review', () => {
  const { dir, git, write, commit } = repo();
  write('f.js', 'function first() {\n  return false;\n}\nfunction second() {\n  return false;\n}\n');
  write('p.bin', Buffer.from([0, 1, 2])); commit('base', 'dev');
  git('checkout', '-qb', 'feature');
  write('f.js', 'function first() {\n  return true;\n}\nfunction second() {\n  return false;\n}\n');
  write('p.bin', Buffer.from([0, 3, 4]));
  const reviewed = commit('feature', 'feature');
  write('f.js', 'function first() {\n  return false;\n}\nfunction second() {\n  return true;\n}\n');
  const moved = commit('move', 'feature');
  assert.equal(sameChange(reviewed, moved, 'dev', dir), false, 'other function');
  write('f.js', 'function first() {\n  return true;\n}\nfunction second() {\n  return false;\n}\n');
  write('p.bin', Buffer.from([0, 5, 6]));
  const binary = commit('binary', 'feature');
  assert.equal(sameChange(reviewed, binary, 'dev', dir), false, 'binary content');
});

test('staging still covers a later commit only when nothing but documents changed since', () => {
  const { dir, git, write, commit } = repo();
  mkdirSync(join(dir, 'docs'));
  write('a.js', '1\n'); const deployed = commit('code');
  write('docs/a.md', 'x\n'); const documents = commit('docs');
  assert.equal(docsOnlySince(deployed, documents, dir), true);
  assert.equal(docsOnlySince(documents, deployed, dir), false, 'not an ancestor');
  git('mv', 'a.js', 'docs/a.js'); const moved = commit('move code into docs');
  assert.equal(docsOnlySince(deployed, moved, dir), false, 'the removed code file counts');
});

test('only a --no-deploy merge carries [skip ci], which holds back the staging deploy', () => {
  const pr = { number: 9, title: '標題', headSha: 'abc' };
  assert.deepEqual(mergeFields(pr, 'squash'), { merge_method: 'squash', commit_title: '標題 (#9)', sha: 'abc' });
  assert.match(mergeFields(pr, 'squash', false).commit_message, /\[skip ci\]/);
});
