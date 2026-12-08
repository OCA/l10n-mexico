This module reconciles the CFDIs downloaded from the SAT by `l10n_mx_sat`
with purchase orders and bills them.

The concepts of a received CFDI (invoice, type I, or credit note, type E)
are saved the first time they are reviewed, and each concept is matched
with one or several purchase order lines, with its quantity in the unit of
the line. A concept can be split among several lines and several concepts
can go to the same line. The matches are saved, so the work can be resumed
later, and the quantity matched with a line by every CFDI never exceeds
its quantity pending to bill (billed, for a credit note).

Once every concept is matched, the vendor bill (or the credit note) is
created in draft from the matches: one line per match linked to its
purchase order line, with the unit, quantity and price of the CFDI and its
XML attached. The
SAT document keeps a reference to the bill so it cannot be used twice.

Besides matching line by line, a CFDI can be billed against whole purchase
orders, its concepts can be billed without purchase order, and it can be
linked to a bill captured by hand. Everything is done in one screen, which
also works on a phone.

## API of the screen (for developers)

The reconciliation screen calls these methods of `l10n_mx_sat.document`:

- `get_purchase_documents(partner_id, domain, limit, offset)`: a page of the
  CFDIs of the vendor received by the current company, newest first, with
  their state: *Not matched*, *Partially matched*, *Ready to bill* or
  *Billed*.
- `get_purchase_concepts()`: the concepts of the CFDI, with their unit and
  their matched and pending quantities. A concept is matched when what is
  left of it is less than half the smallest quantity its purchase order
  lines can take: 13 pieces matched with a line in dozens are 1.08 dozens.
- `get_purchase_lines()`: the purchase order lines of the vendor in the
  currency of the CFDI with a quantity pending to bill (billed, for a credit
  note), oldest order first, with what is left after the matches of other
  CFDIs, plus the lines of the matches of the CFDI, billed ones included.
- `action_purchase_match(concept_ids, purchase_line_ids)`: each concept, in
  order, fills the lines, in order, with its pending quantity.
- `action_purchase_suggest()`: matches the pending concepts, as suggestions,
  with the lines found by `NoIdentificacion` (the **Internal Reference** of
  the product or its **Vendor Product Code**), else by description (the
  description of the line, the name of the product or its **Vendor Product
  Name**, ignoring case and accents), else with the only line with the same
  unit price. Among several lines, the ones with the same unit price go
  first, then the oldest order.
- `action_purchase_unmatch(match_ids, concept_ids, purchase_line_ids)`:
  removes the draft matches of the CFDI given by id, every match of the
  concepts given and every match of the purchase order lines given (a match
  in any of them goes). An empty list removes nothing; with no argument at
  all, every draft match of the CFDI goes. The matches are read and their
  quantity changed directly on `l10n_mx_sat.purchase.match`.
- `action_purchase_create_bill()`: creates the bill (a credit note for a CFDI
  of type E) when every concept is matched. The purchase orders are its
  origin, the series and folio of the CFDI its reference and the date of the
  CFDI its bill date. A billed match can no longer be changed nor removed.
  It also bills the concepts without purchase order or, for a whole CFDI,
  what is pending of its purchase orders.
- `action_purchase_set_no_purchase(concept_ids, no_purchase)`: bills the
  concepts without purchase order, or matches them again.
- `action_purchase_set_orders(order_ids)` and `get_purchase_full_amounts()`:
  the purchase orders of a whole CFDI (none to match it by lines again), and
  the totals of what is pending of them and of the CFDI.
- `get_purchase_bills(limit)` and `action_purchase_link_bill(move_id,
  force)`: the bills of the vendor without CFDI and the link of the CFDI to
  one of them (`force` for a total beyond the tolerance).
