- Unlinking a CFDI from the existing bill it was linked to, keeping the
  bill: today only cancelling or removing the bill releases the CFDI.
- A bill is created from a single CFDI: several CFDIs cannot be billed in one
  bill nor in batch from the list of SAT documents.
- `purchase` rounds the quantity each bill adds to the purchase order line
  when it is in another unit or has more decimals than "Product Unit" (13
  pieces add 1.09 dozens): the line ends over-invoiced (2.01 of 2) and the
  order never reaches "Fully Billed". A CFDI whose quantity is not exact in
  the line accepts one unit of precision left to match when the line has
  nothing free (billed and draft matches of every CFDI take its quantity)
  and the rounding has a source: something already billed (credited, for a
  credit note) or draft matches of other CFDIs not exact in the line. Its
  draft match is reduced by that unit when other CFDI of the line is billed
  first. With many small
  deliveries that match less than they bill (1 piece matches 0.08 dozens and
  bills 0.09) the gap grows 0.01 per bill and the last CFDIs cannot be
  matched. Raise the precision of "Product Unit", or bill the whole CFDI
  against its purchase orders.
- The bill keeps the quantities of the CFDI with up to 6 decimals while it is
  edited and posted, but typing a quantity in the bill rounds it to the
  precision of "Product Unit". A `ValorUnitario` with more decimals than the
  precision of "Product Price" is billed rounded up to that precision (or at
  its `Importe` by unit rounded up, when the quantity at that price falls
  short of an `Importe` rounded up), with a discount that keeps the subtotal
  of the XML: the bill matches the CFDI, but
  its lines show a price and a discount the CFDI does not have. Raise the
  precision of "Product Price" for vendors that use more decimals.
- The taxes of a concept split among several purchase order lines are
  computed line by line: they can differ by 0.01 from the ones of the XML.
- A tax by quota (`TipoFactor="Cuota"`) always goes in a line apart: the
  purchase taxes of Odoo have no equivalent for a quota that changes every
  week.
- The status of the CFDI is checked with the FIEL of the company: without it
  the cancellation relies on the last known status. The check and the
  release of the CFDI on cancellation belong to any bill linked to a SAT CFDI
  and could move to `l10n_mx_sat_vendor_bill`.
- Only the cancel button (`button_cancel`) and removing the bill release its
  CFDI: writing `state` directly (`write({"state": "cancel"})`, an import, a
  server action) leaves the CFDI linked to the cancelled bill. Reset the
  bill to draft and cancel it with the button to release it.
