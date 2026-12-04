"""
Langue et devise du document imprimé : libellés FR / EN / ES, montants, dates et taux.

Une facture française peut être rédigée dans une langue étrangère (l'administration peut en
demander une traduction) et libellée dans une devise étrangère ; seule la TVA doit alors être
indiquée aussi en euros (voir api.issue_invoice, `exchange_rate`).
"""
from __future__ import annotations

from decimal import Decimal

LANGUAGES = [("fr", "Français"), ("en", "English"), ("es", "Español")]
PDF_LANG = {"fr": "fr-FR", "en": "en-GB", "es": "es-ES"}
SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF", "JPY": "¥", "CNY": "¥"}

LABELS = {
    "invoice": {"fr": "Facture", "en": "Invoice", "es": "Factura"},
    "credit_note": {"fr": "Avoir", "en": "Credit note", "es": "Factura rectificativa"},
    "deposit_invoice": {"fr": "Facture d'acompte", "en": "Down payment invoice", "es": "Factura de anticipo"},
    "deposit_deduction": {"fr": "Acompte déduit, facture {number} du {date}",
                          "en": "Less down payment, invoice {number} of {date}",
                          "es": "Anticipo deducido, factura {number} del {date}"},
    "deposits_deducted": {"fr": "Acomptes déduits : {numbers}.", "en": "Down payments deducted: {numbers}.",
                          "es": "Anticipos deducidos: {numbers}."},
    "date": {"fr": "Date", "en": "Date", "es": "Fecha"},
    "sale_date": {"fr": "Date de la vente", "en": "Date of supply", "es": "Fecha de la operación"},
    "due_date": {"fr": "Échéance", "en": "Due date", "es": "Vencimiento"},
    "reference": {"fr": "Référence", "en": "Your reference", "es": "Su referencia"},
    "billed_to": {"fr": "Facturé à", "en": "Billed to", "es": "Facturado a"},
    "delivered_to": {"fr": "Livré à", "en": "Delivered to", "es": "Entregado a"},
    "vat_number": {"fr": "N° TVA", "en": "VAT number", "es": "N.º IVA"},
    "description": {"fr": "Désignation", "en": "Description", "es": "Descripción"},
    "qty": {"fr": "Qté", "en": "Qty", "es": "Cant."},
    "unit_price": {"fr": "PU HT", "en": "Unit price", "es": "Precio unit."},
    "vat": {"fr": "TVA", "en": "VAT", "es": "IVA"},
    "amount": {"fr": "Montant HT", "en": "Net amount", "es": "Importe neto"},
    "rate": {"fr": "Taux", "en": "Rate", "es": "Tipo"},
    "base": {"fr": "Base HT", "en": "Net base", "es": "Base imponible"},
    "total_ht": {"fr": "Total HT", "en": "Total excl. VAT", "es": "Total sin IVA"},
    "total_vat": {"fr": "Total TVA", "en": "Total VAT", "es": "Total IVA"},
    "total_ttc": {"fr": "Total TTC", "en": "Total incl. VAT", "es": "Total con IVA"},
    "already_paid": {"fr": "Déjà réglé", "en": "Already paid", "es": "Ya pagado"},
    "to_pay": {"fr": "Net à payer", "en": "Amount due", "es": "Importe a pagar"},
    "statement": {"fr": "Relevé de règlements", "en": "Statement of payments", "es": "Extracto de pagos"},
    "statement_of": {"fr": "Facture {number} du {date} : total {total}", "en": "Invoice {number} of {date}: total {total}",
                     "es": "Factura {number} del {date}: total {total}"},
    "payment_date": {"fr": "Date", "en": "Date", "es": "Fecha"},
    "payment_amount": {"fr": "Montant TTC", "en": "Amount incl. VAT", "es": "Importe con IVA"},
    "payment_method": {"fr": "Moyen de paiement", "en": "Payment method", "es": "Medio de pago"},
    "payment_reference": {"fr": "Référence", "en": "Reference", "es": "Referencia"},
    "balance_remaining": {"fr": "Reste à payer", "en": "Balance due", "es": "Saldo pendiente"},
    "statement_note": {"fr": "Relevé établi le {date} ; il complète la facture émise, qui n'est pas modifiée.",
                       "en": "Statement drawn up on {date}; it supplements the invoice as issued, which is unchanged.",
                       "es": "Extracto emitido el {date}; completa la factura emitida, que no se modifica."},
    "page": {"fr": "page", "en": "page", "es": "página"},
    "vat_in_eur": {"fr": "TVA en euros : {vat} (cours : 1 EUR = {rate} {currency})",
                   "en": "VAT in euros: {vat} (exchange rate: 1 EUR = {rate} {currency})",
                   "es": "IVA en euros: {vat} (tipo de cambio: 1 EUR = {rate} {currency})"},
    "credit_of": {"fr": "Avoir sur la facture {number} du {date}", "en": "Credit note for invoice {number} of {date}",
                  "es": "Rectificación de la factura {number} del {date}"},
    "paid_on": {"fr": "Facture acquittée le {date}", "en": "Invoice paid on {date}", "es": "Factura pagada el {date}"},
    "pay_on_receipt": {"fr": "Paiement à réception de la facture.", "en": "Payment due on receipt of invoice.",
                       "es": "Pago a la recepción de la factura."},
    "transfer": {"fr": "Règlement par virement : IBAN {iban}", "en": "Payment by bank transfer: IBAN {iban}",
                 "es": "Pago por transferencia: IBAN {iban}"},
    "operations": {"fr": "Nature des opérations : {nature}.", "en": "Nature of supply: {nature}.",
                   "es": "Naturaleza de las operaciones: {nature}."},
    "goods": {"fr": "Livraisons de biens", "en": "Supply of goods", "es": "Entregas de bienes"},
    "services": {"fr": "Prestations de services", "en": "Supply of services", "es": "Prestaciones de servicios"},
    "both": {"fr": "Livraisons de biens et prestations de services", "en": "Supply of goods and services",
             "es": "Entregas de bienes y prestaciones de servicios"},
    "debits": {"fr": "Option pour le paiement de la taxe d'après les débits.",
               "en": "VAT payable on invoicing (option for the debit basis).",
               "es": "Opción por el devengo del impuesto en la facturación."},
    "penalties": {"fr": "En cas de retard de paiement, pénalités au taux de trois fois le taux d'intérêt légal "
                        "(art. L441-10 du code de commerce).",
                  "en": "Late payment penalties: three times the French statutory interest rate "
                        "(art. L441-10 of the French Commercial Code).",
                  "es": "Penalizaciones por demora: tres veces el tipo de interés legal francés "
                        "(art. L441-10 del Código de Comercio francés)."},
    "recovery_fee": {"fr": "Indemnité forfaitaire pour frais de recouvrement : 40 €.",
                     "en": "Fixed compensation for recovery costs: EUR 40.",
                     "es": "Indemnización fija por gastos de cobro: 40 EUR."},
    "no_discount": {"fr": "Pas d'escompte pour paiement anticipé.", "en": "No discount for early payment.",
                    "es": "Sin descuento por pronto pago."},
    "capital": {"fr": "au capital de {capital}", "en": "share capital {capital}", "es": "capital social {capital}"},
}

# Motif d'exonération par défaut des catégories de TVA à taux zéro (UNTDID 5305) et code VATEX
EXEMPTIONS = {
    "G": ("VATEX-EU-G", {"fr": "Exonération de TVA, article 262 I du CGI (exportation).",
                         "en": "VAT exempt: export of goods outside the EU (article 262 I of the French Tax Code).",
                         "es": "Exento de IVA: exportación fuera de la UE (artículo 262 I del CGI francés)."}),
    "K": ("VATEX-EU-IC", {"fr": "Exonération de TVA, article 262 ter I du CGI (livraison intracommunautaire).",
                          "en": "VAT exempt: intra-Community supply (article 138 of Directive 2006/112/EC).",
                          "es": "Exento de IVA: entrega intracomunitaria (artículo 138 de la Directiva 2006/112/CE)."}),
    "AE": ("VATEX-EU-AE", {"fr": "Autoliquidation : TVA due par le preneur (article 283-2 du CGI).",
                           "en": "Reverse charge: VAT to be accounted for by the customer (article 196 of Directive 2006/112/EC).",
                           "es": "Inversión del sujeto pasivo (artículo 196 de la Directiva 2006/112/CE)."}),
    "O": ("VATEX-EU-O", {"fr": "Opération hors du champ d'application de la TVA française.",
                         "en": "Outside the scope of French VAT.",
                         "es": "Operación no sujeta al IVA francés."}),
}
ZERO_VAT_CATEGORIES = [("", "Exonération (E) – motif des paramètres"), ("G", "Exportation hors UE (G)"),
                       ("K", "Livraison intracommunautaire (K)"), ("AE", "Autoliquidation (AE)"),
                       ("O", "Hors champ de la TVA (O)")]

MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def lang_of(language: str) -> str:
    return language if language in LABELS["invoice"] else "fr"


def label(key: str, language: str, **values) -> str:
    text = LABELS[key][lang_of(language)]
    return text.format(**values) if values else text


def number(value, language: str, places: int = 2) -> str:
    raw = f"{Decimal(value):,.{places}f}"  # 1,234.56
    if lang_of(language) == "en":
        return raw
    thousands = " " if language == "fr" else "."
    return raw.replace(",", "\x00").replace(".", ",").replace("\x00", thousands)


def money(value, currency: str, language: str, places: int = 2) -> str:
    """1 234,56 € · €1,234.56 · 1.234,56 € ; devise sans symbole courant : code ISO (1 234,56 CLP)."""
    currency = (currency or "EUR").upper()
    text = number(value, language, places)
    symbol = SYMBOLS.get(currency)
    if lang_of(language) == "en" and symbol and len(symbol) == 1:
        return f"-{symbol}{text[1:]}" if text.startswith("-") else f"{symbol}{text}"
    return f"{text} {symbol or currency}"


def percent(rate, language: str) -> str:
    text = f"{(Decimal(rate) * 100).normalize():f}"
    return (text if lang_of(language) == "en" else text.replace(".", ",")) + " %"


def day(value, language: str) -> str:
    if value is None:
        return ""
    if lang_of(language) == "en":
        return f"{value.day} {MONTHS_EN[value.month - 1]} {value.year}"
    return f"{value:%d/%m/%Y}"
