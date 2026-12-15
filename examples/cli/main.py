#!/usr/bin/env python3
"""CLI application for Grenton connection configuration."""
import logging
import sys

from commands import create_parser


def main() -> None:
    """Main entry point for CLI application."""
    parser = create_parser()
    args = parser.parse_args()

    # Configure logging to stderr based on debug flag
    log_level = logging.DEBUG if args.debug else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    if not args.command:
        parser.print_help()
        sys.exit(1)

    # Dispatch to command handler
    args.handler(args)


if __name__ == "__main__":
    main()

