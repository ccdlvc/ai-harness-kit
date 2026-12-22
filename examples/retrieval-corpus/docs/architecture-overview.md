# Architecture overview

The locker network has four services: the booking API, the locker
controller, the notification worker and the billing job. The booking API owns reservations; the locker
controller talks to the hardware over a message queue; the notification worker sends codes to customers; the
billing job charges carriers once a night.
