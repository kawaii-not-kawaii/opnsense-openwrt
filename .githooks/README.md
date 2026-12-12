# Git hooks

Enable once per clone (worktrees share it):

    git config core.hooksPath "$(git rev-parse --show-toplevel)/.githooks"
    git config oow.testpython <python with urllib3>   # for pre-push

- `pre-commit`: `tools/checks.py --staged` (secrets, private details, syntax, CRLF, size, conflict markers).
- `commit-msg`: subject 1-72 characters, blank second line, no WIP/fixup/squash, same secret scan.
- `pre-push`: `tools/checks.py --range` over every pushed commit, then the unit tests.

Private words (hostnames, real addresses) go in a local deny list outside the repo:
`~/.config/opnsense-openwrt/denylist.txt` or `$OOW_DENYLIST`, one regex per line.

The same checks run in CI (`.github/workflows/checks.yml`), and `main` only accepts
pull requests whose checks passed, so skipping the hooks locally does not get anything in.
