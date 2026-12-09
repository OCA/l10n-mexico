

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

Automatic retries
-----------------

Network errors and the SAT answer 404 ("Error no controlado") do not
stop a request: the cron retries the same request up to 5 times, waiting
15, 30, 60, 120 and 240 minutes, and then sets it in error. The request
form shows the number of automatic retries and the time of the next
attempt. **Retry** on a request in error starts the count again.

A flow does not stop on a request in error. The daily run requests the
range that follows the last completed request; when that range is in
error (for example after the automatic retries, or on the daily limit
5011), the same request is retried once its last update is 20 hours
old.

When the SAT answers 5002 (duplicate request), the request reuses the
SAT request ID of another request with the same parameters that is not
completed, if there is one. Otherwise it stays in error, and the daily
run requests that range starting one second earlier, which the SAT
takes as new parameters. The one second overlap is harmless: documents
are matched by UUID.

Older versions could leave many identical requests in error. To delete
them, keeping the most recent one and those with SAT data, run from
`odoo-bin shell`:

```python
env["l10n_mx_sat.download.request"]._cleanup_duplicate_error_requests()
env.cr.commit()
```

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
