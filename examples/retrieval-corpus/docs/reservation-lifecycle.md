# Reservation lifecycle

A reservation is created as pending, becomes active when the carrier
drops the parcel, and ends as collected, returned or expired. A pending reservation that sees no drop within
24 hours is cancelled. Only the booking API changes the state of a reservation.
