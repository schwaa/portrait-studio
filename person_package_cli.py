"""Import or export a Portrait Studio person package without a server."""

import argparse
import sys
from pathlib import Path

from person_package import PackageError, export_person, import_person


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', required=True, type=Path, help='local person library folder')
    commands = parser.add_subparsers(dest='command', required=True)
    importer = commands.add_parser('import', help='copy a package into the library')
    importer.add_argument('source', type=Path)
    exporter = commands.add_parser('export', help='write an independent package copy')
    exporter.add_argument('person_id')
    exporter.add_argument('destination', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'import':
            created = import_person(args.source, args.library)
        else:
            created = export_person(args.person_id, args.library, args.destination)
    except PackageError as error:
        print(f'Person package: {error}', file=sys.stderr)
        return 1
    print(created)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
