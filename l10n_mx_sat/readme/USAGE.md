

After configuration, the daily cron creates and processes SAT XML
download requests for each enabled company and for each enabled flow.

Manual review
-------------

Open **SAT > Documents** to browse downloaded CFDIs and retenciones.
Search by UUID, issuer or receiver (RFC or name), series/folio, currency or
total. Filter by SAT status, direction, document type, voucher type
(invoices, credit notes, payment complements, payroll, transfers) and
issue date, and group by any of them.
On a CFDI, **Refresh SAT status** asks the SAT public service
(ConsultaCFDIService, no FIEL needed) for its current status.

Open **SAT > Download Requests** to monitor request states, packages,
and errors.

Downstream modules
------------------

Other modules should read from `l10n_mx_sat.document` instead of
calling SAT web services directly.
To check the status of a CFDI that was not downloaded, call
`SatClient.validate_cfdi(issuer_rfc, receiver_rfc, total, uuid)`.

Metadata
--------

Automatic metadata synchronization is not scheduled by this module yet.
Use XML downloads for document storage and wait for the future metadata
refresh logic before expecting SAT status updates from metadata files.
