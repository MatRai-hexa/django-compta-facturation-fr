"""
PDF de la facture et assemblage Factur-X (PDF/A-3 avec le XML CII EN 16931 en pièce jointe).

Polices intégrées (Bitstream Vera, fournie avec ReportLab) et profil de couleurs sRGB : deux
exigences du PDF/A. Le XML est validé par le schéma XSD Factur-X avant d'être joint.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import io
import os

import facturx
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject, TextStringObject
from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import conf, i18n, schematron
from .cii import build_cii, exemption_reason, legal_notes
from .models import InvoicingSettings

FONT, BOLD = "Vera", "VeraBd"
_fonts_ready = False


def _register_fonts():
    global _fonts_ready
    if not _fonts_ready:
        folder = os.path.join(os.path.dirname(rl_config.__file__), "fonts")
        pdfmetrics.registerFont(TTFont(FONT, os.path.join(folder, "Vera.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, os.path.join(folder, "VeraBd.ttf")))
        _fonts_ready = True


class _Format:
    """Montants, taux, dates et libellés dans la langue et la devise de la facture."""

    def __init__(self, invoice):
        self.lang = i18n.lang_of(getattr(invoice, "language", "fr"))
        self.currency = invoice.currency or "EUR"

    def money(self, value, currency=None):
        return i18n.money(value, currency or self.currency, self.lang)

    def rate(self, value):
        return i18n.percent(value, self.lang)

    def day(self, value):
        return i18n.day(value, self.lang)

    def __call__(self, key, **values):
        return i18n.label(key, self.lang, **values)

    def unit_price(self, line):
        """Prix unitaire HT imprimé : arrondi au centime (le montant de la ligne reste celui calculé)."""
        return self.money(line.net_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    def quantity(self, value):
        """Quantité : deux décimales au plus, sans zéros inutiles (4 · 2,5 · 1,13)."""
        text = f"{Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP).normalize():f}"
        return text if self.lang == "en" else text.replace(".", ",")


def _styles(color):
    base = ParagraphStyle("base", fontName=FONT, fontSize=9, leading=12)
    return {
        "base": base,
        "small": ParagraphStyle("small", parent=base, fontSize=7.5, leading=10, textColor=colors.HexColor("#4b5563")),
        "bold": ParagraphStyle("bold", parent=base, fontName=BOLD),
        "title": ParagraphStyle("title", parent=base, fontName=BOLD, fontSize=16, leading=20, textColor=colors.HexColor(color)),
        "right": ParagraphStyle("right", parent=base, alignment=TA_RIGHT),
        "bold_right": ParagraphStyle("bold_right", parent=base, fontName=BOLD, alignment=TA_RIGHT),
    }


def _p(text, style):
    escaped = str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
    return Paragraph(escaped, style)


def render_pdf(invoice, settings: InvoicingSettings) -> bytes:
    _register_fonts()
    branding = conf.branding()
    color = branding.get("color") or "#1f2937"
    s = _styles(color)
    f = _Format(invoice)
    seller = invoice.seller
    buffer = io.BytesIO()
    title = f"{f(_title_key(invoice))} {invoice.number}"
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=title, author=seller.get("name", ""), subject=title,
                            creator="django-facturation-fr", initialFontName=FONT, initialFontSize=9)
    story = []

    # En-tête : vendeur (logo ou nom) et titre
    seller_lines = [seller.get("address", ""), f"{seller.get('postal_code', '')} {seller.get('city', '')}".strip(),
                    seller.get("email", ""), seller.get("phone", "")]
    logo = branding.get("logo_path")
    head = [Image(logo, width=40 * mm, height=16 * mm, kind="proportional")] if logo and os.path.exists(logo) else []
    head.append(_p(seller.get("name", ""), s["bold"]))
    head.append(_p("\n".join(filter(None, seller_lines)), s["small"]))
    sep = ": " if f.lang == "en" else " : "
    dates = [f"{f('date')}{sep}{f.day(invoice.issue_date)}"]
    if invoice.sale_date and invoice.sale_date != invoice.issue_date:
        dates.append(f"{f('sale_date')}{sep}{f.day(invoice.sale_date)}")
    if invoice.due_date and not invoice.is_paid:
        dates.append(f"{f('due_date')}{sep}{f.day(invoice.due_date)}")
    if invoice.buyer_reference:
        dates.append(f"{f('reference')}{sep}{invoice.buyer_reference}")
    header = Table([[head, [_p(title, s["title"]), _p("\n".join(dates), s["base"])]]], colWidths=[95 * mm, 79 * mm])
    header.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [header, Spacer(1, 8 * mm)]

    # Client
    buyer = [invoice.buyer_name, invoice.buyer_address, f"{invoice.buyer_postal_code} {invoice.buyer_city}".strip()]
    if invoice.buyer_country and invoice.buyer_country != "FR":
        buyer.append(invoice.buyer_country)
    if invoice.buyer_siren:
        buyer.append(f"SIREN : {invoice.buyer_siren}")
    if invoice.buyer_vat_number:
        buyer.append(f"{f('vat_number')}{sep}{invoice.buyer_vat_number}")
    blocks = [[_p(f("billed_to"), s["small"]), _p(f("delivered_to") if invoice.delivery_address else "", s["small"])],
              [_p("\n".join(filter(None, buyer)), s["base"]), _p(invoice.delivery_address, s["base"])]]
    client = Table(blocks, colWidths=[87 * mm, 87 * mm])
    client.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [client, Spacer(1, 7 * mm)]

    # Lignes
    rows = [[_p(f(h), s["bold"]) for h in ("description", "qty", "unit_price", "vat", "amount")]]
    spans = []  # lignes de commentaire : une cellule sur toute la largeur, sans montant
    for kind, line in invoice.lines_and_comments():
        if kind == "comment":
            spans.append(("SPAN", (0, len(rows)), (-1, len(rows))))
            rows.append([_p(line["text"], s["bold"] if line.get("title") else s["base"]), "", "", "", ""])
            continue
        rows.append([_p(line.description, s["base"]), _p(f.quantity(line.quantity), s["right"]),
                     _p(f.unit_price(line), s["right"]), _p(f.rate(line.vat_rate), s["right"]),
                     _p(f.money(line.net_amount), s["right"])])
    for allowance in invoice.allowances:
        rows.append([_p(allowance["label"], s["base"]), "", "", _p(f.rate(allowance["vat_rate"]), s["right"]),
                     _p(f.money(-Decimal(allowance["amount"])), s["right"])])
    table = Table(rows, colWidths=[86 * mm, 16 * mm, 26 * mm, 18 * mm, 28 * mm], repeatRows=1)
    table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), 
        # trait entre les colonnes, une ligne sur deux en gris clair
        ("LINEBEFORE", (1, 0), (-1, -1), 0.6, colors.HexColor("#9ca3af")),  # traits verticaux lisibles à l'impression
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor(color)),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        *spans,
    ]))
    story += [table, Spacer(1, 5 * mm)]

    # TVA par taux et totaux
    vat_rows = [[_p(f(h), s["bold"]) for h in ("rate", "base", "vat")]]
    vat_rows += [[_p(f.rate(r["rate"]), s["base"]), _p(f.money(r["base"]), s["right"]), _p(f.money(r["vat"]), s["right"])]
                 for r in invoice.vat_breakdown]
    totals = [[_p(f("total_ht"), s["base"]), _p(f.money(invoice.total_ht), s["right"])],
              [_p(f("total_vat"), s["base"]), _p(f.money(invoice.total_vat), s["right"])],
              [_p(f("total_ttc"), s["bold"]), _p(f.money(invoice.total_ttc), s["bold_right"])]]
    if invoice.paid_amount:
        totals.append([_p(f("already_paid"), s["base"]), _p(f.money(-invoice.paid_amount), s["right"])])
        totals.append([_p(f("to_pay"), s["bold"]), _p(f.money(invoice.balance_due), s["bold_right"])])
    vat_table = Table(vat_rows, colWidths=[20 * mm, 28 * mm, 24 * mm])
    vat_table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#9ca3af")),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 2)]))
    total_table = Table(totals, colWidths=[34 * mm, 30 * mm])
    total_table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("LINEABOVE", (0, 2), (-1, 2), 0.8, colors.HexColor(color))]))
    summary = Table([[vat_table, "", total_table]], colWidths=[76 * mm, 34 * mm, 64 * mm])
    summary.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [summary, Spacer(1, 7 * mm)]

    # Paiement et mentions
    mentions = []
    if invoice.credited_invoice_id:
        mentions.append(invoice.note or f("credit_of", number=invoice.credited_invoice.number,
                                          date=f.day(invoice.credited_invoice.issue_date)) + ".")
    deposits = list(invoice.deducted_deposits.order_by("issue_date", "pk")) if invoice.pk else []
    if deposits:
        mentions.append(f("deposits_deducted", numbers=", ".join(
            f"{d.number} ({f.day(d.issue_date)}, {f.money(d.total_ttc)})" for d in deposits)))
    if invoice.is_paid:
        method = invoice.last_payment_method
        mentions.append(f("paid_on", date=f.day(invoice.settled_at)) + (f" ({method})." if method else "."))
    elif not invoice.is_credit_note:
        mentions.append(invoice.payment_terms or f("pay_on_receipt"))
        if seller.get("iban"):
            mentions.append(f("transfer", iban=seller["iban"]))
    # Nature des opérations d'après les lignes de la facture (à défaut, celle des paramètres)
    natures = {line.nature for line in invoice.lines.all()} - {""}
    category = ("both" if len(natures) > 1 else natures.pop()) if natures else settings.operation_category
    nature = f(category) if category in ("goods", "services", "both") else category
    mentions.append(f("operations", nature=nature))
    if settings.vat_on_debits:
        mentions.append(f("debits"))
    if invoice.total_vat_eur is not None and invoice.currency != "EUR":
        rate = f"{invoice.tax_exchange_rate.normalize():f}"
        mentions.append(f("vat_in_eur", vat=f.money(invoice.total_vat_eur, "EUR"), currency=invoice.currency,
                          rate=rate if f.lang == "en" else rate.replace(".", ",")))
    if any(not Decimal(r["rate"]) for r in invoice.vat_breakdown) and (invoice.vat_exemption or invoice.zero_vat_category
                                                                        or settings.vat_exemption):
        mentions.append(exemption_reason(invoice, settings))
    for code, text in legal_notes(invoice, settings):
        if code in ("PMD", "PMT", "AAB"):
            mentions.append(text)
    for text in mentions:
        story.append(_p(text, s["base"]))
    if invoice.note and not invoice.credited_invoice_id:
        story.append(_p(invoice.note, s["base"]))

    identity = " · ".join(filter(None, [
        " ".join(filter(None, [seller.get("name"), seller.get("legal_form"),
                               f("capital", capital=seller["capital"]) if seller.get("capital") else ""])),
        f"SIREN {seller['siren']}" if seller.get("siren") else "", f"SIRET {seller['siret']}" if seller.get("siret") else "",
        seller.get("rcs"), f"{f('vat')} {seller['vat_number']}" if seller.get("vat_number") else ""]))
    footer = "\n".join(filter(None, [identity, settings.footer]))

    def page_footer(canvas, document):
        canvas.saveState()
        canvas.setFont(FONT, 7)
        canvas.setFillColor(colors.HexColor("#6b7280"))
        y = 10 * mm
        for text in reversed(footer.splitlines()):
            canvas.drawCentredString(A4[0] / 2, y, text[:180])
            y += 3.2 * mm
        canvas.drawRightString(A4[0] - 18 * mm, 6 * mm, f"{invoice.number} - {f('page')} {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=page_footer, onLaterPages=page_footer)
    return buffer.getvalue()


def render_statement(invoice, today=None) -> bytes:
    """
    Relevé de règlements d'une facture, établi à la demande (PDF simple, non archivé) : la facture émise et son
    PDF Factur-X restent inchangés ; le relevé en donne l'état à la date de son édition.
    """
    from django.utils import timezone

    _register_fonts()
    color = conf.branding().get("color") or "#1f2937"
    s = _styles(color)
    f = _Format(invoice)
    seller = invoice.seller
    buffer = io.BytesIO()
    title = f"{f('statement')} - {invoice.number}"
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=title, author=seller.get("name", ""), subject=title,
                            creator="django-facturation-fr", initialFontName=FONT, initialFontSize=9)
    day = today or timezone.localdate()
    story = [_p(seller.get("name", ""), s["bold"]), Spacer(1, 4 * mm), _p(title, s["title"]), Spacer(1, 2 * mm),
             _p(f("statement_of", number=invoice.number, date=f.day(invoice.issue_date), total=f.money(invoice.total_ttc)), s["base"]),
             _p(invoice.buyer_name, s["base"]), Spacer(1, 6 * mm)]
    rows = [[_p(f(key), s["bold"]) for key in ("payment_date", "payment_amount", "payment_method", "payment_reference")]]
    for payment in invoice.payments.all():
        rows.append([_p(f.day(payment.date), s["base"]), _p(f.money(payment.amount), s["right"]),
                     _p(payment.method, s["base"]), _p(payment.reference, s["base"])])
    table = Table(rows, colWidths=[28 * mm, 34 * mm, 55 * mm, 57 * mm])
    table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#9ca3af")),
                               ("LEFTPADDING", (0, 0), (-1, -1), 2)]))
    totals = Table([[_p(f("already_paid"), s["base"]), _p(f.money(invoice.paid_amount), s["right"])],
                    [_p(f("balance_remaining"), s["bold"]), _p(f.money(invoice.balance_due), s["bold_right"])]],
                   colWidths=[40 * mm, 34 * mm], hAlign="RIGHT")
    totals.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), FONT), ("LINEABOVE", (0, 1), (-1, 1), 0.8, colors.HexColor(color))]))
    story += [table, Spacer(1, 5 * mm), totals, Spacer(1, 8 * mm), _p(f("statement_note", date=f.day(day)), s["small"])]
    doc.build(story)
    return buffer.getvalue()


def _title_key(invoice) -> str:
    if invoice.is_credit_note:
        return "credit_note"
    return "deposit_invoice" if getattr(invoice, "is_deposit", False) else "invoice"


def _srgb_profile() -> bytes:
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _add_output_intent(pdf: bytes) -> bytes:
    """Profil de couleurs sRGB (OutputIntent) exigé par le PDF/A."""
    reader = PdfReader(io.BytesIO(pdf))
    writer = PdfWriter(clone_from=reader)
    icc = StreamObject()
    icc._data = _srgb_profile()
    icc.update({NameObject("/N"): NumberObject(3)})
    intent = DictionaryObject({
        NameObject("/Type"): NameObject("/OutputIntent"), NameObject("/S"): NameObject("/GTS_PDFA1"),
        NameObject("/OutputConditionIdentifier"): TextStringObject("sRGB IEC61966-2.1"),
        NameObject("/Info"): TextStringObject("sRGB IEC61966-2.1"),
        NameObject("/DestOutputProfile"): writer._add_object(icc),
    })
    writer._root_object[NameObject("/OutputIntents")] = ArrayObject([writer._add_object(intent)])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def build_facturx_pdf(invoice) -> bytes:
    settings = InvoicingSettings.get()
    xml = build_cii(invoice, settings)
    facturx.xml_check_xsd(xml, flavor="factur-x", level="en16931")  # lève une exception si le XML est invalide
    schematron.check(xml)  # règles métier EN 16931 (si saxonche est installé) ; lève SchematronError
    pdf = _add_output_intent(render_pdf(invoice, settings))
    language = i18n.lang_of(getattr(invoice, "language", "fr"))
    title = f"{i18n.label(_title_key(invoice), language)} {invoice.number}"
    return facturx.generate_from_binary(
        pdf, xml, flavor="factur-x", level="en16931", check_xsd=False, lang=i18n.PDF_LANG[language],
        pdf_metadata={"author": invoice.seller.get("name", ""), "keywords": "Factur-X, facture", "title": title,
                      "subject": f"{title} - {invoice.buyer_name}"})
