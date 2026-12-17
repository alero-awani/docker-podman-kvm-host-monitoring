#!/usr/bin/env python3
import sys

from cmbench_v2.runner import main


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print(
            "Execution interrupted. Completed checkpoints were preserved; "
            "run the same command to resume.",
            file=sys.stderr,
        )
        raise SystemExit(130)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print(
            "Completed checkpoints were preserved. Correct the reported host-level "
            "condition and run the same command to resume.",
            file=sys.stderr,
        )
        raise SystemExit(1)
