Most of the taxes are archived. Activate the ones you need first, as explained in the
configuration section.

**Which tax to use**

- The names of the withholdings end in *WH*, or in *WH ISR* for the ISR ones. Use the
  sales tax when the customer withholds from you, and the purchase tax when you withhold
  from the vendor.
- State taxes start with the code of the state, for example *GUA Cedular Fees 2.5% WH*
  or *CMX ISH 3.5%*. *ISH* is the lodging tax.
- The description of each tax says when it applies: fees, lease, or a supplier in or
  outside the state.

**Customer invoice with withholdings**

1. Create the invoice and add the line.
2. In the *Taxes* column, keep the VAT of the line and add the withholdings.
3. Check the totals and confirm the invoice.

For example, an individual invoices professional fees of 10,000.00 to a company:

| Tax          |    Amount |
| ------------ | --------: |
| Untaxed      | 10,000.00 |
| *16%* (VAT)  |  1,600.00 |
| *10% WH ISR* | -1,000.00 |
| *10.67% WH*  | -1,066.67 |
| **Total**    |  9,533.33 |

If the state also has a cedular tax on fees, add its withholding to the same line. It is
calculated on the untaxed amount too.

**Invoice with lodging tax**

Add the *ISH* tax of the state next to the VAT, only on the lodging lines. Both are
calculated on the price: a night of 1,000.00 in Guanajuato has 160.00 of VAT and 40.00
of *GUA ISH 4%*, 1,200.00 in total.

**Invoice with IEPS on pesticides**

Add the IEPS of the category of the product (*9% IEPS*, *7% IEPS* or *6% IEPS*) next to
the VAT. The VAT is calculated on the price plus the IEPS.

**Vendor bills**

Add the purchase tax in the same way. The state taxes that you withhold are posted to
the account *Local withholding taxes*, with the amount to pay to the state. The lodging
tax that a hotel charges you is part of the expense.

**When the taxes are posted**

The VAT withheld by customers and the lodging tax of sales are cash basis taxes: they
stay in a transition account until the invoice is paid. The withholdings of ISR and of
state taxes are posted with the invoice.

**Default taxes**

To avoid adding the taxes on every invoice, set them in *Sales Taxes* or *Purchase
Taxes* on the product.
