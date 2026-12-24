"""Manage disposable Windows installations and stopped-runtime migrations."""

import argparse
from pathlib import Path

from backend.adapters.database import RecoveryNote, activate, pgctl, provision
from backend.adapters.maintenance import catalog_write, upgrade
from backend.adapters.migration import decide, stage
from backend.adapters.paths import Storage
from backend.backup import backup, restore
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import Period
from backend.exposure import maintain
from backend.market_data import fixture


def main():
    """Apply numerical limits before executing the requested storage maintenance command."""
    from backend.adapters.runtime import limit_threads

    limit_threads()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("--postgresql", type=Path)
    init.add_argument("--datasets", type=Path)
    commands.add_parser("start")
    commands.add_parser("stop")
    commands.add_parser("upgrade")
    commands.add_parser("enroll-exposure").add_argument("--backup-root", type=Path, required=True)
    commands.add_parser("sync-exposure")
    commands.add_parser("backup")
    recovery = commands.add_parser("restore")
    recovery.add_argument("--backup-root", type=Path, required=True)
    recovery.add_argument("--set", required=True)
    recovery.add_argument(
        "--at-risk-us", action="append", type=int, nargs=2, required=True, metavar=("START", "END")
    )
    recovery.add_argument("--postgresql", type=Path)
    recovery.add_argument("--datasets", type=Path)
    staging = commands.add_parser("stage")
    staging.add_argument("--source", type=Path, required=True)
    staging.add_argument("--postgresql", type=Path)
    staging.add_argument("--datasets", type=Path)
    commands.add_parser("cutover")
    commands.add_parser("rollback")
    commands.add_parser("publish").add_argument("--offset", type=int, required=True)
    commands.add_parser("activate").add_argument("version")
    args = parser.parse_args()
    try:
        if args.action == "init":
            provision(Storage.new(args.postgresql, args.datasets))
        elif args.action in {"start", "stop"}:
            pgctl(args.action)
        elif args.action == "backup":
            print(backup())
        elif args.action == "restore":
            periods = tuple(Period(start, end) for start, end in args.at_risk_us)
            counts = restore(args.backup_root, args.set, periods, args.postgresql, args.datasets)
            print(
                f"Restored and stopped. Committed {counts['committed']}, pending {counts['pending']}."
            )
        elif args.action == "stage":
            stage(args.source, Storage.new(args.postgresql, args.datasets))
        elif args.action in {"cutover", "rollback"}:
            decide(rollback=args.action == "rollback")
        elif args.action == "upgrade":
            upgrade()
            print("Diagnostic ledger is up to date.")
        elif args.action in {"enroll-exposure", "sync-exposure"}:
            marker = maintain(getattr(args, "backup_root", None))
            print(f"Verified exposure sequence {marker.sequence} ({marker.digest})")
        else:
            with catalog_write() as storage:
                if args.action == "publish":
                    print(fixture.publish(storage.datasets, args.offset))
                else:
                    activate(storage, args.version)
                    print("Selected for the next backend start.")
    except (OSError, ValueError, KeyError, ExposureFailure) as exc:
        notes = getattr(exc, "__notes__", ())
        warnings = [note for note in notes if isinstance(note, RecoveryNote)]
        parser.error("\n".join([str(exc), *warnings]))


if __name__ == "__main__":
    main()
