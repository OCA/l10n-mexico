Use this module after the PAC connection, issuers, and series are configured in
``l10n_mx_cfdi`` (see that module's Configuration).

## Customers

1. In the Invoicing app, go to Customers > Customers.
2. Create or open a customer with the correct VAT (RFC) and fiscal name.
3. On the **CFDI** tab, set:

   - Fiscal regime
   - Default CFDI usage
   - Default payment method
   - Default payment form

## Products

1. Go to Customers > Products (or open a product from Inventory).
2. Open an existing product or create a new one and enter the general
   information.
3. On the **CFDI** tab, set the SAT product code and unit of measure.

## Branches

The CFDIs of a branch carry its postal code as the place of issue
(*LugarExpedicion*), as the SAT asks for. In Invoicing > Configuration >
Journals, set the **CFDI place of issue** of the sales journal of each branch.
Invoices, credit notes, payment complements and global invoices use it. Without
one, they carry the postal code of the issuer.

## Invoices

1. Go to Customers > Invoices and create a new record.
2. Select the customer. The fiscal data on the partner CFDI tab is required for
   stamping.
3. Add products that have a SAT product code.
4. Open the **CFDI** tab and set the payment method and payment form: PPD with
   the form 99 if it will be paid later, or PUE with the form it was paid with.
   Other combinations are not stamped.
5. Confirm the invoice; it is stamped with the Mexican authority through the
   configured PAC. If **Check SAT list 69-B** is enabled in the CFDI
   settings (disabled by default), the module checks SAT list 69-B before
   signing and refuses the stamp if the customer RFC is listed as Presunto or
   Definitivo. Generic RFCs (``XAXX010101000`` / ``XEXX010101000``) are
   skipped. The list is stored in Odoo and refreshed daily by the scheduled
   action **CFDI: Refresh SAT list 69-B**.
6. Open the linked CFDI document from the invoice (or from the CFDI documents
   menu). The form opens with the PDF and XML. A PAC download error does not
   block the form; the files appear once the PAC returns them.
7. Use Send to deliver the invoice to the customer.

### Import CFDI

- Attach the vendor bill XML file in the chatter.
- Click the **Load from file** button.

## Payments

If the invoice payment method is PPD, the payment is included in the CFDI lines
when you register a payment.
