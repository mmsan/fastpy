# FastPy clean publication v1

Edit and run the project in its normal root source directory. Run
`git-backup.bat` there to publish the approved, sanitized source snapshot to the
private `mmsan/fastpy` repository, branch `main`. Python 3.11 and Git are required.
There is no second persistent source checkout to edit or synchronize.

`git-backup.bat --check` validates the proposed snapshot without network access,
creating Git storage, or changing publication state. Existing GitHub Git login
is required for publishing; the publisher does not create credentials or change
permissions. Nothing runs on a schedule or in the background.

## Private configuration stays local

`publish-files.json` explicitly maps published paths to local source paths. Add
new files deliberately. A `null` value removes a previously published file while
retaining its approved historical path. Files outside this mapping are never
staged or uploaded.

The real root `config.yml` is never a publication input. GitHub's `config.yml`
comes from `config.example.yml`, whose credential fields must stay empty.
GitHub's `api/mysql_batch.py` comes from the connection-free
`publish-examples/mysql_batch.py`. Keep those examples consistent with schema
changes, without inserting real credentials or personal records.

The root source, actual configuration, original `.git` history, local startup,
and any legacy Gitee workflow are not changed by publishing. Audio, crash dumps,
databases, environments, user data, notes, backups and build caches remain
excluded. The two `cmd/` CSV files are aggregate plotting fixtures.

## Disposable publication, not a second project

Each invocation creates its own randomly named checkout in the operating
system's temporary directory. It fetches only GitHub's clean publication history,
checks that history, builds the approved snapshot, and makes a normal non-force
push. It never reads or copies the root project's original Git history, and it
never uses `.github-publish/repo`.

The temporary checkout is removed on normal completion, ordinary errors, and
handled interruption. Only this invocation's checkout is cleaned; there is no
prefix-wide deletion or automatic backup cleanup. A machine crash or forced
process termination can leave its temporary directory behind. The lock's
`owner.json` identifies its process and temporary path for manual recovery.
Confirm that process is no longer running before isolating an interrupted lock
and its exact temporary directory. Do not delete unrelated directories or older
recovery backups.

The ignored `.fastpy-publish-state.json` is a small receipt, not a source copy.
It stores the destination, branch, last confirmed remote SHA and, if needed, one
pending SHA. The ignored `.fastpy-publish.lock` exists only during publication.
Keep the receipt: deleting it intentionally stops automatic publication instead
of silently adopting a new remote state.

## Conflicts and recovery

GitHub's current main SHA must equal the receipt's confirmed baseline. If someone
changed GitHub, publication stops before creating a replacement commit. Reconcile
those changes into the root source first. Then explicitly record the exact
reviewed SHA with:

`git-backup.bat --accept-remote FULL_40_CHARACTER_SHA`

This command validates the snapshot and remote history, records the baseline,
and does not commit or push. It does not merge remote content into local files:
use it only after confirming that the root source incorporates all desired
remote changes. Initial migration uses this same explicit baseline step after
checking the clean legacy publication tip against GitHub.

Concurrent publishers, source edits during snapshotting, unapproved history,
linked control paths and secret detection stop publication. A change to GitHub
during the run also stops the operation; a race at push is rejected by normal
Git fast-forward rules. There is never a force push.

The candidate SHA is saved before push. If the push response is interrupted,
retry checks whether GitHub accepted that exact candidate. It can recover an
accepted candidate or retry an unpublished one; a different remote tip requires
manual reconciliation. After a successful push, the publisher reads back the
remote SHA and all published bytes before marking the receipt confirmed.

Secret scanning is rule based, not a guarantee that arbitrary secrets can be
recognized. Review every newly approved file. Tests use synthetic data and do
not call live APIs or databases.

## Retiring the old publication checkout

After the new publisher passes checks and its receipt is initialized from the
verified remote tip, move only the previously verified, clean
`.github-publish/repo` into an explicitly selected recovery location outside the
source tree. Check that it has no unique commits or local changes first.
Preserve other `.github-publish` contents, existing recovery backups, root `.git`,
and the real local configuration. This is a one-time recoverable move, not a
publisher cleanup action. Do not permanently delete backups as part of it.

The `rem @git-backup-verification script` marker in `git-backup.bat` tells the
backup scheduler to use this script's exit status instead of checking the original
repository upstream. Keep this marker and the batch exit-code contract.
