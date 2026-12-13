import sys


def main() -> None:
    from amcr_import_validation.cli import main as cli_main

    sys.exit(cli_main())
