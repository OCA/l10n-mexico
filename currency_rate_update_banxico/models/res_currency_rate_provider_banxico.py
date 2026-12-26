# Copyright 2025 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from datetime import date, timedelta

import requests

from odoo import fields, models
from odoo.exceptions import UserError

# Series dated by the day the rate is used to settle a payment (fecha de
# liquidación), as SF60653 for USD. Odoo uses a rate from the day after its
# date, so the rate of such a day is stored with the date of the day before.
SETTLEMENT_DATED_CURRENCIES = ("USD",)
ONE_DAY = timedelta(days=1)


class ResCurrencyRateProvider(models.Model):
    _inherit = "res.currency.rate.provider"

    service = fields.Selection(
        selection_add=[("banxico", "Bank of Mexico")],
        ondelete={"banxico": "set default"},
    )
    banxico_token = fields.Char()

    def _get_supported_currencies(self):
        self.ensure_one()
        if self.service != "banxico":
            return super()._get_supported_currencies()
        return ["EUR", "CAD", "JPY", "GBP", "USD"]

    def _obtain_rates(self, base_currency, currencies, date_from, date_to):
        """Get the exchange rates from the provider."""
        self.ensure_one()
        if self.service != "banxico":
            return super()._obtain_rates(base_currency, currencies, date_from, date_to)
        result = {}
        for currency in currencies:
            url = self._get_banxico_webservice_url(currency, date_from, date_to)
            data = self._request_data(url)
            for rate_date, rates in self._process_data(data, currency).items():
                result.setdefault(rate_date, {}).update(rates)
        return result

    def _get_banxico_webservice_url(self, currency, date_from, date_to):
        """Get the URL to request the exchange rates"""
        base_url = "https://www.banxico.org.mx/SieAPIRest/service/v1/series/"
        currencies_map = {
            "EUR": "SF46410",
            "CAD": "SF60632",
            "GBP": "SF46407",
            "JPY": "SF46406",
            "USD": "SF60653",
        }
        if date_from < fields.Date.context_today(self):
            if currency in SETTLEMENT_DATED_CURRENCIES:
                # The rates stored for date_from..date_to are those of the next days.
                date_from, date_to = date_from + ONE_DAY, date_to + ONE_DAY
            return (
                f"{base_url}{currencies_map[currency]}/datos/"
                f"{date_from.strftime('%Y-%m-%d')}/{date_to.strftime('%Y-%m-%d')}"
            )
        return f"{base_url}{currencies_map[currency]}/datos/oportuno"

    def _request_data(self, url):
        try:
            headers = {
                "Bmx-Token": self.banxico_token,
            }
            response = requests.request("GET", url, headers=headers, timeout=10)
            if response.status_code != 200:
                raise UserError(
                    response.json()
                    .get("error", {})
                    .get(
                        "mensaje",
                        self.env._(
                            "Couldn't fetch data. Please contact your administrator."
                        ),
                    )
                )
            return response.json()
        except Exception as e:
            raise UserError(
                self.env._("Couldn't fetch data. Please contact your administrator.")
            ) from e

    def _process_data(self, data, currency):
        result = {}
        records = data.get("bmx", {}).get("series", [{}])[0].get("datos", [])
        for rec in records:
            if rec.get("dato") == "N/E":
                continue
            # Banxico sends the date as dd/mm/yyyy.
            day, month, year = rec["fecha"].split("/")
            rate_date = date(int(year), int(month), int(day))
            if currency in SETTLEMENT_DATED_CURRENCIES:
                rate_date -= ONE_DAY
            result[rate_date] = {currency: 1 / float(rec["dato"])}
        return result
