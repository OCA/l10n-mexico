Configure the FIEL credentials and the download of received CFDIs in
`l10n_mx_sat` (**Settings > Companies > SAT** tab).

The vendor must have the RFC of the CFDI issuer in its **Tax ID** field, and
the company RFC must match the receiver of the CFDI.

## Access rights

Give the users who reconcile the CFDIs the group **Reconcile SAT CFDIs with
Purchases** (**Accounting > SAT CFDIs** in the user form). It lets them read
the received invoices and credit notes downloaded from the SAT and their
concepts, mark the concepts billed without purchase order, and create, change
and remove the matches of their companies.

To read the purchase orders and create the vendor bills they also need one
of these groups, depending on who reconciles in the company:

- **Purchase > User**, for the purchasing team;
- **Accounting > Invoicing** (*Billing*), for accounts payable.

## Settings

In **Purchase > Configuration > Settings > Invoicing > Bills from SAT
CFDIs** set, for each company:

- **Total tolerance** (1.00 by default): the largest difference with the
  total of a CFDI for an existing bill to match it (it is listed as *Same
  total*), for a whole CFDI to be ready to bill against its purchase orders,
  and for linking the CFDI to a bill without asking to confirm.
- **Price tolerance (%)**: a concept is highlighted, and noted in the
  chatter of the bill, when its unit price differs from the one of the
  purchase order line by more than this percentage. The bill always takes
  the price of the CFDI.
- **Learn vendor codes**: when a CFDI is billed, the `NoIdentificacion` of
  each concept is kept as the **Vendor Product Code** of the vendor
  pricelist of the product, so the next CFDI with that code is suggested
  alone.
