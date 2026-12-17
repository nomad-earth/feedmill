# Privacy rules for this public repository

This repository is public. The following are hard requirements, not style
preferences. They are enforced by a combination of repository design, runtime
secret injection, code review, and the limited automated checks described below.

## Never commit

- Personal email addresses. Documentation samples use the reserved
  `example.com` / `example.org` / `example.net` domains; commit metadata uses the
  GitHub noreply address.
- Real names, phone numbers, postal addresses, personal account handles.
- Machine names (`*.local`, `*.lan`), laptop hostnames, home directory paths.
- Credentials: tokens, PATs, app passwords, SMTP keys, mail passwords.
- Subscription lists, feed URLs, mailbox addresses, or anything that reveals what
  a deployment reads and where it delivers.

## What the custom CI currently checks

`tools/privacy_check.py` is a first-pass guard, not a complete data-loss scanner.
It currently checks:

- tracked files for email addresses outside the exact allowlisted domains;
- tracked files for `*.local` / `*.lan` hostnames;
- commit author and committer email metadata, with an exception for recognized
  GitHub Actions bot identities.

It does **not** reliably detect real names, phone numbers, postal addresses,
credentials, feed URLs, source titles, or mailbox content. Those categories remain
forbidden by policy, but protection depends on runtime injection, GitHub secret
scanning/push protection where enabled, private data storage, and human review.

## Runtime data and logs

- Subscription data, the KindleEar database, mailbox settings, and credentials are
  supplied at runtime from a private data repository or secrets; they are not
  committed here.
- `::add-mask::` masks values in the live Actions log display. It does not rewrite
  files saved by `tee` or other output redirection.
- Raw deployment logs must therefore not be uploaded as public workflow artifacts.
  Log tails intended for troubleshooting may be stored in the private data
  repository instead.

## Commit rules

- Author and committer email should be the GitHub noreply address.
- Data and credentials are supplied at runtime from outside the repository; a feature
  that needs them reads them from the environment and never ships them.
- No placeholder files that carry a real address "just in case".

## If a violation slips through

Open an issue titled `privacy: <what>` and revert or rewrite the commit first. An
address is public the moment it is pushed; deleting the file afterwards does not
unpublish it.
