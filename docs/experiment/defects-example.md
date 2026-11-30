# Defects at the reviewed commit

## D1 tenant-key
Site: `cache_key()` in `src/cache.c`.
Failure: the key omits the tenant id, so a second tenant's request reads
the first tenant's cached entry.

## D2 retry-count
Site: the retry loop in `send_batch()`.
Failure: the counter resets on every partial send, so a persistent
failure retries forever instead of stopping after three attempts.
