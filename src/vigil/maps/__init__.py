"""The map drawn from plain data: which files a repository has, and what agents did in them.

Nothing here reads a disk's files, runs git, or knows where a repository is. A machine draws its own
map with it (`vigil.touches.view`), and so does a hub, which may not load `vigil.touches`. Decision:
`docs/adr/0019-listed-repositories-on-the-hub.md`."""
