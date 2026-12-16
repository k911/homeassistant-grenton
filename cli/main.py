"""Run the CLI directly from a repository checkout."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from grenton_cli.main import main

    main()
