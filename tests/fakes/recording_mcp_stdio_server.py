"""Record calls before handing them to the frozen stdio test server."""
import json
import sys

import mcp_stdio_server as server

handle = server.handle


def record(message):
    if message.get("method") == "tools/call":
        with open(sys.argv[2], "a", encoding="utf-8") as log:
            print(json.dumps(message.get("params") or {}), file=log)
    handle(message)


if __name__ == "__main__":
    server.handle = record
    server.main()
