# Retry policy

Calls to the locker controller are retried three times with exponential backoff
starting at 200 milliseconds and capped at 5 seconds. A request that still fails is parked in the dead letter
queue and an operator is paged after ten parked requests in an hour.
