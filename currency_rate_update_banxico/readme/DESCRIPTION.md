This module extends *Currency Rate Update* with the [Banxico](https://www.banxico.org.mx/)
exchange rate web service for Mexican companies.

It adds **Bank of Mexico** as a currency rate provider and supports EUR, CAD, JPY,
GBP, and USD rates published by Banxico.

The USD rate is the one Banxico publishes to settle obligations in dollars
payable in Mexico (series SF60653, by settlement date): the rate published in
the *Diario Oficial de la Federación* the business day before. Odoo uses a rate
from the day after its date, so the rate that settles a day is stored with the
date of the day before: on each date, Odoo converts dollars with the rate that
settles that date.
