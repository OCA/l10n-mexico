## Stamp log

Every CFDI the PAC stamps is written to the stamp log (Settings > Technical >
CFDI > Stamp log) as soon as the PAC returns it, in a transaction of its own.
When something fails after the stamp and the transaction is rolled back, the
CFDI stays valid at the SAT with no document in Odoo: an orphan.

- Stamping the same record again reuses its orphan stamp, but only for the same
  CFDI (except its date). If the CFDI changed, the orphan is not reused.
- An hourly job marks each stamp as registered or orphan.
- An orphan is cancelled from the log with **Cancelar en el SAT** (reason 02).
  While the receiver has to accept the cancellation, the log shows
  **Cancelación pendiente**: the CFDI is still valid. The hourly job, or
  **Consultar en el SAT**, asks how it ended: cancelled, or an orphan again if
  the receiver rejected it.
- A payment registered with the payment wizard is rolled back with its stamp,
  so the next attempt is a new payment and never reuses it: its orphan has to
  be cancelled from the log.
