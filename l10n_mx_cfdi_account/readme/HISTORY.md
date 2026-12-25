## 19.0.2.0.0

- The amounts and taxes of the CFDI come from the tax engine Odoo uses to
  post the invoice, so the CFDI total is the one of the invoice. It can change
  by cents in companies that round the taxes globally, and in prices with taxes
  included and a discount.
- The taxes of the payment complement come from the stamped invoice.
- The SAT tax is taken only from the *SAT Tax Type* of the tax, no longer from
  its name. The upgrade sets it in the taxes that were recognized as ISR or IEPS
  by their name, and logs each one. A tax without a type raises an error when the
  CFDI is generated instead of being sent as IVA.
- Taxes with the *Local* type (state withholdings such as the *impuesto cedular*,
  or the lodging tax) go in the *Impuestos Locales* complement, with the label of
  the tax on invoices as their name.
