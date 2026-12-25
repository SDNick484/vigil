"""`vigil audit verify`: check the hash chain of this machine's audit log (`vigil.fleet.audit`).

Read-only: it creates nothing. Exit status 0 when the chain holds (or there is no log yet), 1 when
a row is broken, and 2 when the log cannot be read."""

import argparse
import contextlib
import json
import sqlite3
import sys

from vigil.config import Config
from vigil.fleet.audit import Chain, verify
from vigil.paths import fleet_path

NOTE = (
    "This does not show rows deleted from the end, or a chain that was made again: "
    "compare the last hash with the hub's copy."
)


def _read() -> Chain | None:
    """The chain, or None when there is no log. Raises sqlite3.Error."""
    path = fleet_path()
    if not path.exists():
        return None
    with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        found = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit'")
        return None if found.fetchone() is None else verify(conn)


class AuditCommand:
    name = "audit"
    help = "Check the log of the actions vigil took on this machine."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        actions = parser.add_subparsers(dest="audit_action", metavar="ACTION", required=True)
        text = "Check the chain of hashes and print the first broken row."
        actions.add_parser("verify", help=text, description=text)

    def run(self, args: argparse.Namespace, config: Config) -> int:
        try:
            chain = _read()
        except sqlite3.Error as error:
            print(f"vigil: cannot read {fleet_path()}: {error}", file=sys.stderr)
            return 2
        if chain is None:
            print(f"No audit log in {fleet_path()}: nothing was recorded, or it was deleted.")
            return 0
        if chain.broken is not None:
            row = chain.broken.row
            print(f"Broken at row {ascii(row['seq'])}: {chain.broken.why}.")
            # As JSON in ASCII: what a hand put in a row must not reach the terminal as it is.
            print(json.dumps(row, default=repr))
            print(f"The {chain.rows} rows before it hold.")
            return 1
        print(f"{chain.rows} rows, and the chain holds. Last hash: {chain.last_hash or 'none'}")
        print(NOTE)
        return 0


COMMAND = AuditCommand()
