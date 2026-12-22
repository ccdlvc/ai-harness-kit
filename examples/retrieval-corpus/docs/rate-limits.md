# Rate limits

The booking API accepts 50 requests per second per carrier key. Above that it answers
429 with a Retry-After header. Internal callers use a separate key without a limit, which is never handed out
to carriers.
