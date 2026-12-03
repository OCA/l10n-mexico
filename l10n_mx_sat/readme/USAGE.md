

After configuration, the daily cron creates and processes SAT XML
download requests for each enabled company and for each enabled flow.

Manual review
-------------

Open **SAT > Documents** to browse downloaded CFDIs and retenciones.
Use filters for company, SAT status, direction, and document type.

Open **SAT > Download Requests** to monitor request states, packages,
and errors.

Automatic retries
-----------------

Network errors and the SAT answer 404 ("Error no controlado") do not
stop a request: the cron retries the same request up to 5 times, waiting
15, 30, 60, 120 and 240 minutes, and then sets it in error. The request
form shows the number of automatic retries and the time of the next
attempt. **Retry** on a request in error starts the count again.

Downstream modules
------------------

Other modules should read from `l10n_mx_sat.document` instead of
calling SAT web services directly.

Metadata
--------

Automatic metadata synchronization is not scheduled by this module yet.
Use XML downloads for document storage and wait for the future metadata
refresh logic before expecting SAT status updates from metadata files.
