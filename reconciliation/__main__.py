"""File gateway, local application server and export commands."""

import argparse
import json
import sys
from pathlib import Path

from .repository import BusyWrite, ReconciliationError
from .service import Reconciliation, write_export

from .validation import is_loopback

def parser():
    cli = argparse.ArgumentParser(description="Synthetic production order reconciliation")
    cli.add_argument("--db", type=Path, default=Path(".local/demo.sqlite3"))
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("demo-seed", help="Load the replayable synthetic fixtures")
    for source in ("erp", "mes"):
        command = commands.add_parser(f"ingest-{source}", help=f"Import a v1 {source.upper()} file")
        command.add_argument("file", type=Path)
    server = commands.add_parser("serve", help="Start the loopback review app")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8000)
    current = commands.add_parser("export-current", help="Write the current accepted period snapshot")
    current.add_argument("--period", required=True)
    current.add_argument("--out", type=Path, required=True)
    historical = commands.add_parser("export-settlement", help="Write one historical order settlement")
    historical.add_argument("--site", required=True)
    historical.add_argument("--order", required=True)
    historical.add_argument("--version", type=int, required=True)
    historical.add_argument("--out", type=Path, required=True)
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    if args.command == "serve" and not is_loopback(args.host):
        cli.error("The simulated review app must bind to loopback.")
    if args.command.startswith("export-"):
        database = args.db.resolve()
        protected = {database, Path(f"{database}-wal"), Path(f"{database}-shm")}
        if args.out.resolve() in protected:
            cli.error("Choose an export path outside the SQLite database and its sidecars.")
    try:
        service = Reconciliation(args.db)
        match args.command:
            case "serve":
                from .web import create_app
                create_app(service).run(host=args.host, port=args.port)
            case "demo-seed":
                print(json.dumps(service.demo_seed(), sort_keys=True))
            case "ingest-erp" | "ingest-mes":
                print(json.dumps(service.import_file(args.command[-3:].upper(), args.file), sort_keys=True))
            case "export-current":
                write_export(args.out, service.export_current(args.period))
            case "export-settlement":
                write_export(args.out, service.export_settlement(args.site, args.order, args.version))
    except BusyWrite as error:
        print(error, file=sys.stderr)
        return 75
    except (OSError, ReconciliationError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
