# Contributing

Python 3.14 on Linux (WSL2 counts). Set up a virtualenv and install with dev extras:

    python3.14 -m venv .venv
    .venv/bin/pip install -e ".[dev]"

The verification gate, which CI runs exactly:

    ruff check . && ruff format --check . && mypy && pytest

## Releasing

1. In one PR: set `version` in `pyproject.toml` (the only place it is written), rename the
   changelog's `[Unreleased]` section to `[X.Y.Z] - YYYY-MM-DD`, add an empty `[Unreleased]` section
   above it, and update the sample `vigil --version` output in the README.
2. After the merge, the owner tags the merge commit and pushes the tag. Nothing else tags:

       git fetch origin
       git tag -a vX.Y.Z -m "vigil X.Y.Z" <merge commit>
       git push origin vX.Y.Z

3. A versioned Gentoo ebuild can follow, once the tag's archive exists. In
   `packaging/gentoo/dev-util/vigil/`, copy `vigil-9999.ebuild` to `vigil-X.Y.Z.ebuild`, and in the
   copy:
   - take `git-r3` off the `inherit` line and remove `EGIT_REPO_URI`;
   - fetch the tag's archive, which unpacks to the default `${S}`:

         SRC_URI="https://github.com/SDNick484/vigil/archive/refs/tags/v${PV}.tar.gz -> ${P}.gh.tar.gz"

   - replace the "Live ebuild" comment with `KEYWORDS="~amd64"`;
   - check that `RDEPEND` is what `pyproject.toml` lists at that tag.

   Then copy it to the overlay, and run `ebuild vigil-X.Y.Z.ebuild manifest` and `pkgcheck scan`
   there before installing it. Keep `vigil-9999.ebuild` as it is.

Rules of the road:

- One PR per issue, with `Closes #N` in the description.
- Conventional commit messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
- Every PR adds one line under `[Unreleased]` in `CHANGELOG.md`.
- vigil never writes under the Claude home (`~/.claude`). Tests never launch a real Claude session
  or terminal; use the `fake_bin` fixture, which puts recording fakes on `PATH`.
- The repository is public: no real names, home paths, hostnames, emails, tokens or session
  content in any committed file, fixtures included. Use placeholders.
  `python scripts/privacy_check.py` checks the tree (`--staged` what you are about to commit,
  `--range main..HEAD` a branch and its commits); CI runs it as the `privacy` job.

See `CLAUDE.md` for the full constraints and the places where new code is appended.
