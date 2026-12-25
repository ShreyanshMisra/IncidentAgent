from acme.db import Database

# 10 steady connections, 20 burst. A request waits this long for a free one.
POOL_SIZE = 10
MAX_OVERFLOW = 20
POOL_TIMEOUT_S = 4.0

database = Database(
    pool_size=POOL_SIZE, max_overflow=MAX_OVERFLOW, pool_timeout=POOL_TIMEOUT_S
)
