"""Start the API. On Windows psycopg's async driver needs a selector event loop, which uvicorn
won't pick by default, so we set the policy and run the server ourselves."""
import asyncio
import sys

import uvicorn

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main() -> None:
    config = uvicorn.Config("app.main:app", host="127.0.0.1", port=8000, loop="none", log_level="info")
    asyncio.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
