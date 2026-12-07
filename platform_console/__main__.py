"""Run the NovaLake console: ``python -m platform_console [--host 0.0.0.0] [--port 8090]``.

The ``console`` Compose service runs it; the gateway serves it at http://novalake.localhost.
"""

import argparse
import os
import sys
from typing import List, Optional

import uvicorn

from platform_console.app import create_app

DEFAULT_PORT = 8090


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NovaLake console (read-only web application).")
    parser.add_argument("--host", default=os.getenv("NOVALAKE_CONSOLE_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("NOVALAKE_CONSOLE_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)
    uvicorn.run(create_app(), host=args.host, port=args.port, proxy_headers=True, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
