# ADR 0008: The hub stays a native OpenRC service, not a container

Status: Accepted (2026-12-23), with the design. This differs from the brief, which asked for Docker on
the always-on host. The owner confirmed the native service.

## Context

vigil's hub already runs natively on Alpine under OpenRC. The owner's deploy tool, `ha-deploy`,
installs it in release mode: every green merge to `main` is fetched, built without privileges,
snapshotted, activated, health-checked against the new commit, and rolled back automatically on
failure. CI rehearses that path in an Alpine container. The tool has no Docker mode, and the
repository has no Dockerfile.

## Decision

1. Keep the hub as a native OpenRC service deployed by the existing tool.
2. The hub database migrates when it is opened, as the index does, so the manifest needs no
   `migrate` step.
3. Keep the database in the existing data directory, so no registry change is needed on the host.
4. Mark pull requests that change hub storage or ingest with the `hold-deploy` label until the
   owner releases them.
5. Collectors run as OpenRC user services or user-level processes. No systemd unit is added.

## Consequences

- A merge to `main` is a deploy. The long-lived branch never deploys.
- Documentation and test changes do not deploy. Changes to scripts and packaging do.
- A rollback restores the data snapshot, and the collectors resend what was lost (ADR 0005).
- The hub must become healthy within 60 seconds, including migrations.
- "Deploy steps" for the owner reduce to merging the pull request, unless the host registry needs
  an edit.

## Alternatives

- **A container, as the brief asked.** It would add a second deployment path beside a tested one,
  and give up the snapshot and rollback the tool already provides. Worth revisiting only if the
  owner wants every app on the host packaged the same way.
