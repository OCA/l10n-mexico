Open **Purchase > Orders > Reconcile SAT CFDIs** or **Accounting > Vendors >
Reconcile SAT CFDIs**. The **Reconcile SAT CFDIs** button of a confirmed
purchase order, the **SAT CFDIs** button of a vendor and the **Reconcile with
Purchases** button of a received invoice or credit note in **SAT > Documents**
open the screen on that vendor (and on that CFDI).

1. Choose the **Vendor**. Its CFDIs received by the current company are
   listed newest first, 20 at a time (**Show 20 more**), with their state:
   *Not matched*, *Partial*, *Ready* or *Billed*. Search them by folio (with
   or without its series: `A-1052` or `A 1052`), UUID, issue date or total,
   as you type, and filter
   them by **Not billed** (on by default), **Invoices (I)**, **Credit notes
   (E)** and **Last 90 days**.
2. Click a CFDI. Its concepts are on the left, with their quantity, unit
   price and what is pending to match; the purchase order lines of the vendor
   it can take are on the right (the billed ones, for a credit note), with
   what is pending of each. Click the purchase orders above the lines to hide
   or show their lines.
3. Check one or several concepts and one or several lines and click
   **Match**: each concept, in order, fills the lines, in order. A line whose
   unit does not convert to the unit of a checked concept is flagged, and
   matching them asks to confirm: the bill takes the quantity and price of
   the CFDI in the unit of the line. **Suggest matches** matches the pending
   concepts with the lines found by code, description or price.
4. The matches are listed below with the quantity to bill, in the unit of the
   line, the purchase order and line, its amount and what to review (a
   different unit price or a unit that does not convert). Suggestions are
   tagged *Suggested*. Change the quantity to bill in place. Uncheck
   **Apply** to undo a match: it stays in its row, struck through, to check it
   again and apply it back; or click **Remove**. Unchecking a matched concept
   or a line the CFDI takes entirely undoes their matches.
5. Once every concept is matched (*Ready*), click **Create bill** (**Create
   credit note** for a CFDI of type E) to open the draft bill. Errors of the
   server are shown in a dialog.

The progress is saved as it is made: the matches of a CFDI are kept until it
is billed. The vendor and the CFDI are kept in the address of the page, so a
reload or the **Back** button of the browser opens them again.

## On a phone

On a narrow screen (a phone) the screen shows one section at a time, in tabs:
**CFDIs**, **Concepts** (with the concepts done of the total, e.g. *1/3*),
**PO lines** and **Summary** (the matches, the bills to link and the totals of
a whole CFDI). Opening a CFDI goes to its concepts. Each action is in the tab
it applies to: **Suggest matches** in **Concepts**, **Whole CFDI against
POs** in **PO lines** and **Link to an existing bill** in **Summary**; each
one opens the tab it fills. Check the concepts, go to **PO lines**, check the
lines and click **Match** in the panel at the bottom, which shows how many of
each are chosen. **Create bill** stays at the top of the page.

## Other ways to bill a CFDI

- **Add without PO**, under the state of a concept not matched: the concept
  is billed without purchase order line (*Without PO*). The bill line takes
  the product of its vendor code (`NoIdentificacion` in the **Vendor Product
  Code** of a product of the vendor, as learned when billing), if any, the
  quantity and price of the CFDI and the taxes of the XML; its account is the
  one of the product, or the expense account of the journal without product,
  as any bill line. **Match with a PO** takes it back. The CFDI is *Ready*
  once every concept is matched or without PO. A CFDI with only concepts
  without PO is billed to the vendor of its RFC, without origin.
- **Whole CFDI against POs**, when the CFDI and the orders do not have the
  same detail (an order of many lines billed with one concept, or the other
  way around): check one or several purchase orders of the vendor. The bill
  takes what is pending to bill of their lines (less the draft matches of
  other CFDIs), at the prices and taxes of the orders, as the **Create Bill**
  button of a purchase order does. The total of the CFDI and of what is pending are
  shown: they must not differ by more than the **Total tolerance** of the
  company (1.00 by default): until then the CFDI is not *Ready* and
  **Create bill** is disabled. A difference of the untaxed amount with the
  CFDI (`SubTotal` less `Descuento`) within that tolerance goes in a line
  apart, *Difference with the CFDI*, in the account and with the taxes of the
  line of largest amount, only when it brings the total of the bill closer to
  the one of the CFDI: not when the taxes differ (a CFDI with IEPS or without
  IVA); a difference left is noted in the chatter of the bill. The total of
  the bill created is checked again: beyond the tolerance, nothing is billed.
  A CFDI is billed either whole or by lines: the
  button is disabled while the CFDI has matches or concepts without PO, and
  **Match by lines** drops the orders chosen. Credit notes are always matched
  by lines.
- **Link to an existing bill**, for a bill captured by hand: it lists the
  bills (credit notes, for a CFDI of type E) of the vendor in the currency of
  the CFDI, not cancelled and without SAT CFDI, the ones with the reference
  of the CFDI (its series and folio, or its UUID) first, then the closest by
  total, then by date, telling whether their reference is the one of the
  CFDI and whether their total is within the tolerance. **Link** attaches the
  XML of the CFDI to the bill, imported as for a bill created from the CFDI,
  without changing its lines; a total beyond the tolerance asks to confirm,
  even with the same reference, and is noted in the chatter. With
  `l10n_mx_sat_vendor_bill`, a bill with the UUID of another CFDI is not
  listed, and a bill that already has the UUID of the CFDI comes first: the
  CFDI is linked to it, not to another bill nor billed apart, and its XML
  is not attached again. That UUID is unique, cancelled bills included: a
  cancelled bill with it must be reset to draft, and the CFDI linked to it.
  The draft matches, the concepts without PO and the orders of a whole CFDI
  are dropped: the bill is the one of the CFDI, and they would keep the
  purchase order lines reserved. A link cannot be undone from the screen:
  cancelling (or removing) the bill releases the CFDI, as any bill of a
  CFDI.

A credit note (type E) is matched with the billed purchase order lines: it
can take what is billed less what is credited, draft credit notes and the
draft matches of other credit notes included. When its `CfdiRelacionados`
names the CFDI of a bill already linked, **Suggest matches** looks first in
the lines of that bill, and the credit note reverses it.

When `product_unspsc` is installed, the quantity and the unit price of a
concept are converted from its SAT unit (`ClaveUnidad`) to the unit of the
purchase order line to match it. The bill keeps the unit, quantity and price
of the CFDI, so its amounts are the ones of the XML: when a concept is split
among several lines, the last one takes the rest of its quantity.

The taxes of the bill come from the XML, not from the purchase order:

- Each tax of a concept takes the active purchase tax of the company with the
  same SAT tax, factor type and rate (`l10n_mx_tax_type`,
  `l10n_mx_factor_type`; withholdings negative). With several equivalent
  taxes, the one of the purchase order line wins, then the one of lowest
  sequence: with two "ISR -10%" taxes, a line that has "ISR -10% Fees" keeps
  it, and a line without any takes the first one in the list of taxes. A
  concept without taxes in the CFDI goes without taxes.
- The equivalent tax is taken only when its amount over the line reproduces
  the `Importe` of the XML (one cent off at most): an IEPS that goes in the
  base of the IVA in Odoo but not in the CFDI (or the other way around), or
  with another base, does not.
- A tax without equivalent (an IEPS by quota, an archived tax, one that does
  not reproduce the XML) goes in a line apart, in the account of the product,
  with the IVA when the IVA base of the CFDI takes it. A note in the chatter
  of the bill lists those taxes by concept.
- When the IVA base is lower than the amount of the concept (the IEPS within
  the price of the fuel), the product line keeps the quantity and price of
  the CFDI with a discount that leaves its subtotal at the base, and the rest
  goes in a line apart without taxes.

The lines apart have no purchase order line: they do not change the billed
quantities of the order.

Cancelling a bill with a CFDI checks the status of the CFDI in the SAT (with
the FIEL of the company; the last known status when it cannot be checked).
A CFDI still valid asks to confirm the cancellation. Once the bill is
cancelled or removed, the CFDI is unlinked from it and its matches go back to
draft, so a valid CFDI can be billed again.

The **Not billed** filter of **SAT > Documents** lists the received CFDIs that
still have no vendor bill.
