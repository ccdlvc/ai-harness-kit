# Dead letter queue

Messages that failed every retry land in the dead letter queue with their
last error. An operator replays them from the console after fixing the cause; replay keeps the original
message id so the controller can drop duplicates.
