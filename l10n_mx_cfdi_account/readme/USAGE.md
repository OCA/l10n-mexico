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

## Invoices

1. Go to Customers > Invoices and create a new record.
2. Select the customer. The fiscal data on the partner CFDI tab is required for
   stamping.
3. Add products that have a SAT product code.
4. Open the **CFDI** tab and set the payment method and payment form.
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

## Credit notes and compensations

- A customer credit note is stamped when it is posted, related (TipoRelacion
  01) to the CFDI set by hand on its **CFDI** tab or, else, to the invoice it
  reverses. A credit note without either, such as a discount, is stamped when it
  is fully reconciled, related to the invoices it is applied to.
- When the balance of a stamped credit note pays a stamped PPD invoice that its
  CFDI is not related to, a payment complement with payment form 17
  (compensation) is stamped for that invoice. An invoice the credit note is
  related to is already lowered by its CFDI, so it gets no compensation.
- A credit note in another currency than the invoice, applied from the
  outstanding credits of the invoice, is applied with the exchange rate of the
  day it is applied: the day of the payment for the SAT. The complement says
  what was applied, with its taxes in the currency of the credit note. Applied
  any other way, Odoo uses the rate of the credit note's date: the compensation
  is not stamped, and a note on the invoice says so.

## For other modules

``account.bank.statement.line._l10n_mx_cfdi_create_payment_cfdi()`` stamps the
payment complements of the PPD invoices a statement line pays. This module
doesn't call it: a module that registers payments through statement lines,
such as one for the point of sale, calls it when they are reconciled.
