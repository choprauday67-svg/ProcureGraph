"""Start the API. On Windows psycopg's async driver needs a selector event loop, which uvicorn
won't pick by default, so we set the policy and run the server ourselves."""
import asyncio
import os
import sys

import uvicorn

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main() -> None:
    # Locally: 127.0.0.1:8000. On a host: HOST=0.0.0.0 and the platform's PORT; it terminates HTTPS in front
    # of us, so trust its X-Forwarded-* headers.
    config = uvicorn.Config(
        "app.main:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        loop="none",
        log_level="info",
        proxy_headers=True,
        timeout_graceful_shutdown=10,  # open live-activity streams never end by themselves
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
    asyncio.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
