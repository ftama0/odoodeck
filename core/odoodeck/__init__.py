"""OdooDeck core."""

import logging

__version__ = "0.1.10"

# Silent unless `odoodeck serve` adds the core.log handler (diagnostics.setup_core_log).
logging.getLogger("odoodeck").addHandler(logging.NullHandler())
