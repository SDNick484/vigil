"""Which paths of a change to flag, because a file there can run something or instruct an agent: CI
configuration, agent instructions and settings, git hooks and attributes, build and install scripts,
and dependency manifests. A flag asks the reviewer to look. It blocks nothing, and a path without
one is not thereby safe."""

from fnmatch import fnmatchcase

_FOLDERS = frozenset(
    # CI, agents, git hooks, and editors and tools that run what a repository tells them to.
    ".github .gitlab .circleci .buildkite .woodpecker "
    ".claude .agents .agent .gemini .codex .cursor "
    ".husky .githooks githooks git-hooks .git-hooks "
    ".vscode .devcontainer .cargo".split()
)

_NAMES = (
    # CI
    ".gitlab-ci.yml .travis.yml .drone.yml .cirrus.yml .woodpecker.yml .woodpecker.yaml "
    "appveyor.yml .appveyor.yml azure-pipelines.yml bitbucket-pipelines.yml cloudbuild.yaml "
    "cloudbuild.yml jenkinsfile "
    # Agents
    "claude.md claude.local.md agents.md agents.override.md gemini.md .mcp.json .cursorrules "
    # Git, and the hooks by their names, whatever folder they are in
    ".gitattributes .gitmodules .gitconfig .lfsconfig .pre-commit-config.yaml "
    ".pre-commit-config.yml lefthook.yml lefthook.yaml "
    "applypatch-msg pre-applypatch post-applypatch pre-commit pre-merge-commit prepare-commit-msg "
    "commit-msg post-commit pre-rebase post-checkout post-merge pre-push pre-receive post-receive "
    "post-update reference-transaction push-to-checkout pre-auto-gc post-rewrite "
    "sendemail-validate fsmonitor-watchman post-index-change "
    # Build and install
    "makefile gnumakefile *.mk cmakelists.txt *.cmake meson.build justfile .justfile taskfile.yml "
    "dockerfile dockerfile.* *.dockerfile containerfile docker-compose*.yml docker-compose*.yaml "
    "compose.yml compose.yaml configure configure.ac *build*.sh *install*.sh *bootstrap*.sh "
    "*setup*.sh *deploy*.sh build install bootstrap setup.py setup.cfg tox.ini noxfile.py "
    "build.rs build.xml *.gradle *.gradle.kts gradlew gradlew.bat gradle-wrapper.* pom.xml mvnw "
    "mvnw.cmd rakefile *.ebuild *.eclass pkgbuild apkbuild .envrc .tool-versions mise.toml "
    # Dependencies
    "pyproject.toml *requirements*.txt *requirements*.in *constraints*.txt pipfile pipfile.lock "
    "poetry.lock uv.lock pdm.lock pylock*.toml environment.yml environment.yaml pip.conf "
    "package.json package-lock.json npm-shrinkwrap.json yarn.lock pnpm-lock.yaml "
    "pnpm-workspace.yaml bun.lock bun.lockb .npmrc .yarnrc .yarnrc.yml deno.json deno.lock "
    "cargo.toml cargo.lock go.mod go.sum go.work gemfile gemfile.lock *.gemspec composer.json "
    "composer.lock flake.nix flake.lock *.csproj packages.lock.json nuget.config"
).split()


def is_sensitive(path: str) -> bool:
    """Whether to flag `path`, relative to the repository's root, with `/` between its parts. Case
    does not count: some file systems find `.GitHub` under the name `.github`."""
    *folders, name = path.casefold().split("/")
    # A symlink or a submodule can stand where one of the folders is expected.
    if name in _FOLDERS or not _FOLDERS.isdisjoint(folders):
        return True
    return any(fnmatchcase(name, pattern) for pattern in _NAMES)
