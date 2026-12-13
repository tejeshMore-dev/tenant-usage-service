"""Lets the worker run with: python -m tenant_usage.worker"""

import asyncio

from tenant_usage.worker.main import main

asyncio.run(main())
