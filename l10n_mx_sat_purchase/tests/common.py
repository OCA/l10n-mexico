# Copyright 2026 Jarsa
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from lxml import etree

from odoo import Command

# Fictitious RFCs: the SAT test RFC for the company and a made-up one for the vendor.
COMPANY_RFC = "EKU9003173C9"
VENDOR_RFC = "XIA190128J61"
OTHER_RFC = "XOT190128J61"


class PurchaseMatchCommon:
    """Company, vendor, CFDI and purchase order of the reconciliation tests."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref("base.main_company")
        cls.company.write({"vat": COMPANY_RFC, "country_id": cls.env.ref("base.mx").id})
        cls.mxn = cls.env.ref("base.MXN")
        cls.mxn.active = True
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "Soluciones Demo",
                "vat": VENDOR_RFC,
                "country_id": cls.env.ref("base.mx").id,
            }
        )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "IVA 16% (test)",
                "amount": 16,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": cls.company.id,
                "l10n_mx_tax_type": "iva",
                "l10n_mx_factor_type": "Tasa",
            }
        )
        cls.product = cls._create_product("Service", default_code="SRV-001")
        cls.request = cls.env["l10n_mx_sat.download.request"].create(
            {
                "company_id": cls.company.id,
                "document_kind": "cfdi",
                "direction": "received",
                "request_type": "xml",
                "date_from": "2026-02-01 00:00:00",
                "date_to": "2026-02-28 23:59:59",
                "state": "downloading",
            }
        )
        cls.document = cls._create_document("AAAAAAAA-0000-0000-0000-000000000001")
        cls.order = cls._create_order()
        cls.Match = cls.env["l10n_mx_sat.purchase.match"]

    @classmethod
    def _create_product(cls, name, default_code=None, vendor_code=None):
        vals = {"name": name, "type": "service", "purchase_method": "purchase"}
        if default_code:
            vals["default_code"] = default_code
        if vendor_code:
            vals["seller_ids"] = [
                Command.create(
                    {"partner_id": cls.vendor.id, "product_code": vendor_code}
                )
            ]
        return cls.env["product.product"].create(vals)

    @classmethod
    def _create_document(
        cls,
        uuid,
        issuer_rfc=VENDOR_RFC,
        total=None,
        moneda="MXN",
        concepts=None,
        series="A",
        folio="1",
        voucher_type="I",
        company=None,
        related=None,
    ):
        """Create a received CFDI with ``concepts``: dicts with ``description``,
        ``quantity``, ``price_unit`` and optionally ``code``
        (NoIdentificacion), ``unit`` (ClaveUnidad), ``amount`` (Importe, by
        default quantity × price rounded), ``discount`` and ``tax``
        (False for a concept without IVA, "exempt" for an exempt one, or a
        list of (node, Impuesto, TipoFactor, TasaOCuota, Base, Importe), with
        node "Traslado" or "Retencion"). ``related``: UUIDs of the
        ``CfdiRelacionados``."""
        concepts = concepts or [
            {"description": "Service", "quantity": 1, "price_unit": 1422.41}
        ]
        subtotal = discount = taxes = 0.0
        nodes = []
        for concept in concepts:
            amount = concept.get(
                "amount", round(concept["quantity"] * concept["price_unit"], 2)
            )
            concept_discount = concept.get("discount", 0.0)
            base = amount - concept_discount
            subtotal += amount
            discount += concept_discount
            attributes = {
                "ClaveProdServ": "01010101",
                "Cantidad": concept["quantity"],
                "ClaveUnidad": concept.get("unit", "E48"),
                "Unidad": concept.get("unit_name"),
                "Descripcion": concept["description"],
                "ValorUnitario": concept["price_unit"],
                "Importe": f"{amount:.2f}",
                "NoIdentificacion": concept.get("code"),
                "Descuento": f"{concept_discount:.2f}" if concept_discount else None,
                "ObjetoImp": "02",
            }
            node = "<cfdi:Concepto " + " ".join(
                f'{name}="{value}"'
                for name, value in attributes.items()
                if value is not None
            )
            if isinstance(concept.get("tax"), list):
                kinds = {"Traslado": [], "Retencion": []}
                for kind, code, factor, rate, tax_base, importe in concept["tax"]:
                    taxes += importe if kind == "Traslado" else -importe
                    kinds[kind].append(
                        f'<cfdi:{kind} Base="{tax_base:.2f}" Impuesto="{code}" '
                        f'TipoFactor="{factor}" TasaOCuota="{rate}" '
                        f'Importe="{importe:.2f}"/>'
                    )
                node += (
                    "><cfdi:Impuestos>"
                    + "".join(
                        f"<cfdi:{group}>{''.join(kinds[kind])}</cfdi:{group}>"
                        for kind, group in (
                            ("Traslado", "Traslados"),
                            ("Retencion", "Retenciones"),
                        )
                        if kinds[kind]
                    )
                    + "</cfdi:Impuestos></cfdi:Concepto>"
                )
            elif concept.get("tax") == "exempt":
                node += (
                    "><cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado "
                    f'Base="{base:.2f}" Impuesto="002" TipoFactor="Exento"/>'
                    "</cfdi:Traslados></cfdi:Impuestos></cfdi:Concepto>"
                )
            elif concept.get("tax", True):
                tax = round(base * 0.16, 2)
                taxes += tax
                node += (
                    "><cfdi:Impuestos><cfdi:Traslados><cfdi:Traslado "
                    f'Base="{base:.2f}" Impuesto="002" TipoFactor="Tasa" '
                    f'TasaOCuota="0.160000" Importe="{tax:.2f}"/>'
                    "</cfdi:Traslados></cfdi:Impuestos></cfdi:Concepto>"
                )
            else:
                node += "/>"
            nodes.append(node)
        total = total or f"{subtotal - discount + taxes:.2f}"
        related_node = (
            '<cfdi:CfdiRelacionados TipoRelacion="01">'
            + "".join(f'<cfdi:CfdiRelacionado UUID="{uuid}"/>' for uuid in related)
            + "</cfdi:CfdiRelacionados>"
            if related
            else ""
        )
        xml = f"""<?xml version="1.0" encoding="utf-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0"
    Serie="{series}" Folio="{folio}"
    Fecha="2026-02-10T10:00:00" SubTotal="{subtotal:.2f}" Moneda="{moneda}"
    {f'Descuento="{discount:.2f}"' if discount else ""} Total="{total}"
    TipoDeComprobante="{voucher_type}" MetodoPago="PUE" LugarExpedicion="06600">
    {related_node}
    <cfdi:Emisor Rfc="{issuer_rfc}" Nombre="SOLUCIONES DEMO" RegimenFiscal="601"/>
    <cfdi:Receptor Rfc="{COMPANY_RFC}" Nombre="ESCUELA KEMPER URGATE"
        DomicilioFiscalReceptor="06600" RegimenFiscalReceptor="603" UsoCFDI="G03"/>
    <cfdi:Conceptos>{"".join(nodes)}</cfdi:Conceptos>
    <cfdi:Complemento>
        <tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
            Version="1.1" UUID="{uuid}" FechaTimbrado="2026-02-10T10:05:00"/>
    </cfdi:Complemento>
</cfdi:Comprobante>""".encode()
        document = cls.env["l10n_mx_sat.document"]._upsert_from_xml(
            etree.fromstring(xml), xml, company or cls.company, cls.request
        )
        # l10n_mx_sat_vendor_bill, when installed, bills every received CFDI
        document.vendor_bill_id.unlink()
        document._sat_write({"vendor_bill_id": False})
        return document

    @classmethod
    def _create_order(cls, partner=None, lines=None, confirm=True):
        """Order with ``lines``: (product, quantity, price) tuples."""
        lines = lines or [(cls.product, 1, 1422.41)]
        order = cls.env["purchase.order"].create(
            {
                "partner_id": (partner or cls.vendor).id,
                "currency_id": cls.mxn.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_qty": quantity,
                            "price_unit": price,
                            "tax_ids": [Command.set(cls.tax.ids)],
                        }
                    )
                    for product, quantity, price in lines
                ],
            }
        )
        if confirm:
            order.button_confirm()
        return order
