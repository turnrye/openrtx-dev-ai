# GitHub (`github`)

Every repo in the OpenRTX organisation (forks skipped), refreshed hourly with the user's `gh` login (`GITHUB_TOKEN`/`GH_TOKEN` also work; anonymous access is too rate-limited for a first sync).

- **`items`**: issues and PRs: `repo` (`OpenRTX/OpenRTX`), `number`, `is_pr`, `state`, `title`, `body`, `author`, `labels` (JSON), `created_at`, `updated_at`, `closed_at`, `merged_at`, `url`, `data` (the raw API object).
- **`comments`**: everything said on an item: `kind` (`comment`, `review_comment` with `path` and `line`, `review` with `state` such as APPROVED or CHANGES_REQUESTED), `repo`, `number`, `author`, `author_association` (the commenter's role in the repo: OWNER, MEMBER, CONTRIBUTOR, NONE, …), `body`, `created_at`, `url`. Review comments also have `thread` (the id of the thread's first comment; group by it to read a conversation), `in_reply_to`, `commit_id` and `original_commit_id` (the PR commit the comment was written against), and `data` holds the `diff_hunk` it quotes.
- **`pulls`**: one row per PR: `base_ref` (the target branch: `master`, `release-v0.5.0`, `Retevis-c62`, …), `head_repo` and `head_ref` (where it came from), `base_sha`, `head_sha`, `merge_commit_sha`, `merged_by`, `draft`.
- **`pr_commits`**: every commit seen in a PR: `sha`, `author_name`, `author_email`, `author_login`, `author_date` (UTC), `committer_name`, `committer_date`, `subject`, `message`, `first_seen`, `last_seen`, `in_head` (0 = a force-push dropped it). Commits are never deleted, but GitHub keeps no history of force-pushes, so dropped commits are known only from when the cache first saw the PR.
- **`pr_files`**: the files a PR's current head changes: `path`, `status` (added, modified, removed, renamed), `additions`, `deletions`, `previous_path`.
- **`pr_events`**: timeline events about branches and commits: `event` (`head_ref_force_pushed` with the new head in `commit_id`, `merged` with the merge result, `referenced` by a commit, `base_ref_changed`, `closed`, `reopened`), `actor`, `commit_id`, `created_at`.
- **`versions`**: earlier copies of an item, one per `updated_at` seen.
- **`repos`**: `full_name`, `archived`, `has_issues`, `description`, `pushed_at`.
- **`search`** (FTS5): titles, bodies and every comment and review, with `repo`, `number`, `src`, `at`, `url`.

```sql
-- What a maintainer asked for in reviews of PRs about a topic
SELECT c.repo || '#' || c.number AS ref, c.created_at, c.kind, c.path, c.body
FROM github.comments c
WHERE c.author = 'silseva' AND c.kind IN ('review', 'review_comment')
  AND (c.repo, c.number) IN (SELECT repo, number FROM github.search WHERE search MATCH 'clang-format')
ORDER BY c.created_at

-- Reviewer feedback in a time window (by comment date, so older PRs count too),
-- without the PR author's own replies or bots, one conversation after another
SELECT c.repo || '#' || c.number AS ref, p.base_ref, c.author, c.author_association,
       c.created_at, c.path, c.body, c.url
FROM github.comments c JOIN github.items i USING (repo, number)
LEFT JOIN github.pulls p USING (repo, number)
WHERE c.created_at >= '2026-09-11' AND c.author <> i.author AND c.author NOT LIKE '%[bot]'
ORDER BY c.repo, c.number, coalesce(c.thread, c.id), c.created_at

-- Open PRs by author, newest activity first
SELECT repo || '#' || number, author, title, updated_at FROM github.items
WHERE is_pr = 1 AND state = 'open' ORDER BY updated_at DESC

-- PRs that touched a file
SELECT f.repo || '#' || f.number AS pr, f.status, i.title, i.merged_at
FROM github.pr_files f JOIN github.items i USING (repo, number)
WHERE f.path = 'scripts/clang_format.sh' ORDER BY f.number DESC

-- PRs mentioned in Office Hours notes, with their state today
SELECT l.meeting_date, l.ref, i.state, i.merged_at, i.title
FROM pad.links l JOIN github.items i ON l.ref = i.repo || '#' || i.number
ORDER BY l.meeting_date DESC
```

- Review discussion is where most design decisions live; search comments, not just titles.
- A PR's `state` is `closed` when merged; check `merged_at`. Maintainers often integrate by rebasing or autosquashing on their side, so a merged PR's `merge_commit_sha` and commit SHAs may not be on any branch.

## Commits and PRs, including rewritten history

Maintainers rebase, autosquash `fixup!` commits and force-push integration branches (`release-v0.5.0`, `Retevis-c62`), so a commit on a branch often has a different SHA from the one in its PR. Try these in order, from exact to fuzzy:

1. **The exact SHA**: a PR commit, a merge result, or a commit that referenced the PR.
2. **Author and author date** (+ subject): rebase, autosquash, amend and conflict resolution keep them. Fails only after `--reset-author`/`--ignore-date`, or when one commit swallows another author's.
3. **`fixup!`/`squash!`/`amend!` subjects** name the commit they change, so a PR of fixups points at its target even after the fixups are squashed away.
   One commit often appears in several PRs (stacked PRs, a PR re-opened as a new one): about a fifth of author/date pairs do. Prefer the merged PR whose `base_ref` is the branch you found the commit on, then the earliest.
4. **In git**, with the PR heads fetched (GitHub keeps the last head of every PR): `git patch-id --stable` matches the same diff after a clean rebase or a reword; `git range-diff OLD_BASE..PR_HEAD NEW_BASE..BRANCH` pairs a whole series with its rewritten version even when fixups were squashed in (`!` = changed, `=` = identical).

```sql
-- 1. Commit -> PR by SHA (prefixes work)
SELECT repo || '#' || number AS pr, 'pr commit' AS how, in_head FROM github.pr_commits WHERE sha LIKE '467db95d%'
UNION ALL SELECT repo || '#' || number, 'merge result', NULL FROM github.pulls WHERE merge_commit_sha LIKE '467db95d%'
UNION ALL SELECT repo || '#' || number, event, NULL FROM github.pr_events WHERE commit_id LIKE '467db95d%'

-- 2. Commit -> PR after a rewrite. Get the commit's author and author date in UTC first:
--    TZ=UTC git log -1 --date=format-local:%Y-%m-%dT%H:%M:%SZ --format='%an|%ae|%ad|%s' 467db95d
SELECT repo || '#' || number AS pr, sha, subject, in_head, p.base_ref
FROM github.pr_commits JOIN github.pulls p USING (repo, number)
WHERE author_date = '2026-09-12T06:23:26Z' AND author_name = 'OE3ANC'

-- 3. PRs that changed a commit through fixups
SELECT repo || '#' || number AS pr, sha, subject, author_date FROM github.pr_commits
WHERE subject IN ('fixup! c62: add audio and LSF framework', 'squash! c62: add audio and LSF framework',
                  'amend! c62: add audio and LSF framework')

-- PR -> its commits (then find each on a branch by author date, below)
SELECT sha, author_name, author_date, subject, in_head FROM github.pr_commits
WHERE repo = 'OpenRTX/OpenRTX' AND number = 510 ORDER BY in_head DESC, author_date
```

```sh
# Branch commits keyed by author date in UTC, to join with pr_commits.author_date
TZ=UTC git log upstream/master upstream/release-v0.5.0 \
    --date=format-local:%Y-%m-%dT%H:%M:%SZ --format='%H|%an|%ad|%s'

# Every PR's last head as local refs, for patch-id and range-diff
git fetch upstream '+refs/pull/*/head:refs/remotes/upstream/pr/*'
git range-diff "$(git merge-base upstream/pr/510 upstream/master)..upstream/pr/510" \
    upstream/master..upstream/Retevis-c62
```
