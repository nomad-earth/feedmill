# Privacy rules for this public repository

This repository is public. The following rules are hard requirements, not style
preferences. CI (`.github/workflows/privacy.yml`) fails the build when one is broken.

## Never commit

- Personal email addresses. Only `*@users.noreply.github.com` is allowed in commit
  metadata; documentation samples use `example.com` / `example.org`.
- Real names, phone numbers, postal addresses, personal account handles.
- Machine names (`*.local`, `*.lan`), laptop hostnames, home directory paths.
- Credentials: tokens, PATs, app passwords, SMTP keys, mail passwords.
- Subscription lists, feed URLs, mailbox addresses, or anything that reveals what
  a deployment reads and where it delivers.

## Commit rules

- Author and committer email must be the GitHub noreply address.
- Data and credentials are supplied at runtime from outside the repository; a feature
  that needs them reads them from the environment and never ships them.
- No placeholder files that carry a real address "just in case".

## If a violation slips through

Open an issue titled `privacy: <what>` and revert or rewrite the commit first. An
address is public the moment it is pushed; deleting the file afterwards does not
unpublish it.
