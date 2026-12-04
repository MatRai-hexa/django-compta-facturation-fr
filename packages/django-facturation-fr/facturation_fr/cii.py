"""
XML de la facture au format UN/CEFACT CII, profil Factur-X EN 16931.

L'ordre des éléments suit le schéma XSD (vérifié à chaque génération).
"""
from decimal import Decimal

from lxml import etree

from . import i18n

NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "qdt": "urn:un:unece:uncefact:data:standard:QualifiedDataType:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
}
GUIDELINE = "urn:cen.eu:en16931:2017"
TYPE_CODES = {"invoice": "380", "credit_note": "381", "deposit": "386"}  # UNTDID 1001 (386 : facture d'acompte)


def type_code(invoice) -> str:
    return TYPE_CODES["deposit"] if invoice.is_deposit and not invoice.is_credit_note else TYPE_CODES[invoice.kind]


def comment_notes(invoice):
    """
    Lignes de commentaire dans le XML. La norme EN 16931 ne connaît pas de ligne sans montant : toute ligne de
    facture (BG-25) porte quantité, prix, montant et TVA. Un commentaire devient donc la note (BT-127) de la
    ligne facturée qui le suit, plusieurs commentaires étant réunis (une note par ligne au plus) ; ceux qui
    suivent la dernière ligne deviennent une note d'en-tête (BT-22, sujet AAI : information générale).
    Renvoie ({position de ligne: texte}, [textes de fin]).
    """
    by_line, trailing = {}, []
    positions = [line.position for line in invoice.lines.all()]
    for comment in sorted(invoice.comments or [], key=lambda c: int(c.get("position", 0))):
        target = next((p for p in positions if p > int(comment.get("position", 0))), None)
        if target is None:
            trailing.append(comment["text"])
        else:
            by_line.setdefault(target, []).append(comment["text"])
    return {p: "\n".join(texts) for p, texts in by_line.items()}, trailing


def _el(parent, tag, text=None, **attrs):
    prefix, name = tag.split(":")
    element = etree.SubElement(parent, f"{{{NS[prefix]}}}{name}", **attrs)
    if text is not None:
        element.text = str(text)
    return element


def _amount(value, places=2):
    return f"{Decimal(value):.{places}f}"


def _percent(rate):
    return f"{(Decimal(rate) * 100).normalize():f}"


def _date(parent, tag, day, qualified=False):
    holder = _el(parent, tag)
    _el(holder, "qdt:DateTimeString" if qualified else "udt:DateTimeString", f"{day:%Y%m%d}", format="102")


def _category(rate, zero="E"):
    """Code UNTDID 5305 : S taux normal ; sans TVA, la catégorie de la facture (E par défaut)."""
    return "S" if Decimal(rate) > 0 else (zero or "E")


def exemption_reason(invoice, settings) -> str:
    """Motif d'exonération : celui de la facture, sinon celui des paramètres, sinon celui de la catégorie."""
    if invoice.vat_exemption:
        return invoice.vat_exemption
    if invoice.zero_vat_category in i18n.EXEMPTIONS:
        return i18n.EXEMPTIONS[invoice.zero_vat_category][1][i18n.lang_of(invoice.language)]
    return settings.vat_exemption or "Exonération de TVA"


def _tax(parent, rate, zero):
    tax = _el(parent, "ram:CategoryTradeTax" if parent.tag.endswith("AllowanceCharge") else "ram:ApplicableTradeTax")
    _el(tax, "ram:TypeCode", "VAT")
    category = _category(rate, zero)
    _el(tax, "ram:CategoryCode", category)
    if category != "O":  # hors champ de la TVA : pas de taux (BR-O-05)
        _el(tax, "ram:RateApplicablePercent", _percent(rate))
    return tax


def _party(parent, tag, name, address, postal_code, city, country, siren="", vat_number="", email="", fiscal=False):
    party = _el(parent, tag)
    _el(party, "ram:Name", name)
    if siren:
        organization = _el(party, "ram:SpecifiedLegalOrganization")
        _el(organization, "ram:ID", siren, schemeID="0002")  # 0002 : SIREN
    postal = _el(party, "ram:PostalTradeAddress")
    if postal_code:
        _el(postal, "ram:PostcodeCode", postal_code)
    if address:
        _el(postal, "ram:LineOne", address)
    if city:
        _el(postal, "ram:CityName", city)
    _el(postal, "ram:CountryID", (country or "FR").upper())
    if email:
        uri = _el(party, "ram:URIUniversalCommunication")
        _el(uri, "ram:URIID", email, schemeID="EM")
    if vat_number:
        registration = _el(party, "ram:SpecifiedTaxRegistration")
        _el(registration, "ram:ID", vat_number.replace(" ", ""), schemeID="VA")
    elif fiscal and siren:  # sans n° de TVA (franchise en base) : numéro fiscal (BT-32), exigé avec une exonération (BR-E-02)
        registration = _el(party, "ram:SpecifiedTaxRegistration")
        _el(registration, "ram:ID", siren, schemeID="FC")
    return party


def legal_notes(invoice, settings):
    """Mentions réglementaires (code de sujet UNTDID 4451) : capital et RCS, pénalités, indemnité, escompte."""
    seller = invoice.seller
    language = getattr(invoice, "language", "fr")
    notes = []
    capital = i18n.label("capital", language, capital=seller["capital"]) if seller.get("capital") else ""
    identity = " ".join(filter(None, [seller.get("legal_form"), capital, seller.get("rcs")]))
    if identity:
        notes.append(("REG", f"{seller.get('name', '')} {identity}".strip()))
    if invoice.is_business and settings.late_penalties:
        # Texte des paramètres ; le texte par défaut (français) est traduit dans la langue du document
        default = settings.late_penalties.strip() == i18n.LABELS["penalties"]["fr"]
        notes.append(("PMD", i18n.label("penalties", language) if default else settings.late_penalties))
        notes.append(("PMT", i18n.label("recovery_fee", language)))
        notes.append(("AAB", i18n.label("no_discount", language)))
    if invoice.note:
        notes.append(("", invoice.note))
    return notes


def build_cii(invoice, settings) -> bytes:
    seller = invoice.seller
    root = etree.Element(f"{{{NS['rsm']}}}CrossIndustryInvoice", nsmap=NS)
    context = _el(root, "rsm:ExchangedDocumentContext")
    _el(_el(context, "ram:GuidelineSpecifiedDocumentContextParameter"), "ram:ID", GUIDELINE)

    document = _el(root, "rsm:ExchangedDocument")
    _el(document, "ram:ID", invoice.number)
    _el(document, "ram:TypeCode", type_code(invoice))
    _date(document, "ram:IssueDateTime", invoice.issue_date)
    line_notes, trailing = comment_notes(invoice)
    for code, content in legal_notes(invoice, settings) + [("AAI", text) for text in trailing]:
        note = _el(document, "ram:IncludedNote")
        _el(note, "ram:Content", content)
        if code:
            _el(note, "ram:SubjectCode", code)

    transaction = _el(root, "rsm:SupplyChainTradeTransaction")
    for line in invoice.lines.all():
        item = _el(transaction, "ram:IncludedSupplyChainTradeLineItem")
        line_document = _el(item, "ram:AssociatedDocumentLineDocument")
        _el(line_document, "ram:LineID", line.position)
        if line.position in line_notes:  # BT-127 : commentaires qui précèdent la ligne
            _el(_el(line_document, "ram:IncludedNote"), "ram:Content", line_notes[line.position])
        _el(_el(item, "ram:SpecifiedTradeProduct"), "ram:Name", line.description)
        price = _el(_el(item, "ram:SpecifiedLineTradeAgreement"), "ram:NetPriceProductTradePrice")
        _el(price, "ram:ChargeAmount", f"{line.net_price.normalize():f}" if line.net_price else "0")
        _el(_el(item, "ram:SpecifiedLineTradeDelivery"), "ram:BilledQuantity", f"{line.quantity.normalize():f}",
            unitCode=line.unit)
        settlement = _el(item, "ram:SpecifiedLineTradeSettlement")
        _tax(settlement, line.vat_rate, invoice.zero_vat_category)
        _el(_el(settlement, "ram:SpecifiedTradeSettlementLineMonetarySummation"), "ram:LineTotalAmount",
            _amount(line.net_amount))

    agreement = _el(transaction, "ram:ApplicableHeaderTradeAgreement")
    if invoice.buyer_reference:
        _el(agreement, "ram:BuyerReference", invoice.buyer_reference)
    # Opération hors champ de la TVA (catégorie O) : aucun n° de TVA, ni du vendeur ni de l'acheteur (BR-O-02)
    not_subject = invoice.zero_vat_category == "O" and any(not Decimal(row["rate"]) for row in invoice.vat_breakdown)
    _party(agreement, "ram:SellerTradeParty", seller.get("name", ""), seller.get("address", ""), seller.get("postal_code", ""),
           seller.get("city", ""), seller.get("country", "FR"), seller.get("siren", ""),
           "" if not_subject else seller.get("vat_number", ""), seller.get("email", ""), fiscal=True)
    _party(agreement, "ram:BuyerTradeParty", invoice.buyer_name, invoice.buyer_address, invoice.buyer_postal_code,
           invoice.buyer_city, invoice.buyer_country, invoice.buyer_siren, "" if not_subject else invoice.buyer_vat_number,
           invoice.buyer_email)
    if invoice.buyer_reference:
        _el(_el(agreement, "ram:BuyerOrderReferencedDocument"), "ram:IssuerAssignedID", invoice.buyer_reference)

    delivery = _el(transaction, "ram:ApplicableHeaderTradeDelivery")
    intra_eu = invoice.zero_vat_category == "K"
    if intra_eu:  # livraison intracommunautaire : pays de livraison et date de livraison (BR-IC-11, BR-IC-12)
        ship_to = _el(delivery, "ram:ShipToTradeParty")
        _el(_el(ship_to, "ram:PostalTradeAddress"), "ram:CountryID", (invoice.buyer_country or "FR").upper())
    if invoice.sale_date or intra_eu:
        _date(_el(delivery, "ram:ActualDeliverySupplyChainEvent"), "ram:OccurrenceDateTime",
              invoice.sale_date or invoice.issue_date)

    settlement = _el(transaction, "ram:ApplicableHeaderTradeSettlement")
    vat_in_eur = invoice.currency != "EUR" and invoice.total_vat_eur is not None
    if vat_in_eur:
        _el(settlement, "ram:TaxCurrencyCode", "EUR")  # BT-6 : TVA aussi exprimée en euros
    _el(settlement, "ram:InvoiceCurrencyCode", invoice.currency)
    if seller.get("iban") and not invoice.is_paid:
        means = _el(settlement, "ram:SpecifiedTradeSettlementPaymentMeans")
        _el(means, "ram:TypeCode", "58")  # virement SEPA
        _el(_el(means, "ram:PayeePartyCreditorFinancialAccount"), "ram:IBANID", seller["iban"].replace(" ", ""))
    for row in invoice.vat_breakdown:
        tax = _el(settlement, "ram:ApplicableTradeTax")
        _el(tax, "ram:CalculatedAmount", _amount(row["vat"]))
        _el(tax, "ram:TypeCode", "VAT")
        category = _category(row["rate"], invoice.zero_vat_category)
        if category != "S":
            _el(tax, "ram:ExemptionReason", exemption_reason(invoice, settings))
        _el(tax, "ram:BasisAmount", _amount(row["base"]))
        _el(tax, "ram:CategoryCode", category)
        if category in i18n.EXEMPTIONS:
            _el(tax, "ram:ExemptionReasonCode", i18n.EXEMPTIONS[category][0])
        if settings.vat_on_debits:
            _el(tax, "ram:DueDateTypeCode", "5")  # TVA exigible à la date de facturation (option pour les débits)
        if category != "O":
            _el(tax, "ram:RateApplicablePercent", _percent(row["rate"]))
    for allowance in invoice.allowances:
        charge = _el(settlement, "ram:SpecifiedTradeAllowanceCharge")
        _el(_el(charge, "ram:ChargeIndicator"), "udt:Indicator", "false")
        _el(charge, "ram:ActualAmount", _amount(allowance["amount"]))
        _el(charge, "ram:Reason", allowance["label"])
        _tax(charge, allowance["vat_rate"], invoice.zero_vat_category)
    paid = invoice.paid_amount
    due = invoice.total_ttc - paid
    if due > 0:
        terms = _el(settlement, "ram:SpecifiedTradePaymentTerms")
        _el(terms, "ram:Description", invoice.payment_terms or "Paiement à réception")
        if invoice.due_date:
            _date(terms, "ram:DueDateDateTime", invoice.due_date)
    summation = _el(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    _el(summation, "ram:LineTotalAmount", _amount(invoice.lines_total))
    if invoice.allowances_total:
        _el(summation, "ram:AllowanceTotalAmount", _amount(invoice.allowances_total))
    _el(summation, "ram:TaxBasisTotalAmount", _amount(invoice.total_ht))
    _el(summation, "ram:TaxTotalAmount", _amount(invoice.total_vat), currencyID=invoice.currency)
    if vat_in_eur:
        _el(summation, "ram:TaxTotalAmount", _amount(invoice.total_vat_eur), currencyID="EUR")  # BT-111
    _el(summation, "ram:GrandTotalAmount", _amount(invoice.total_ttc))
    if paid:
        _el(summation, "ram:TotalPrepaidAmount", _amount(paid))
    _el(summation, "ram:DuePayableAmount", _amount(due))
    # BG-3 : facture annulée par l'avoir, ou factures d'acompte déduites de la facture finale
    preceding = [invoice.credited_invoice] if invoice.credited_invoice_id else []
    if invoice.pk:
        preceding += list(invoice.deducted_deposits.order_by("issue_date", "pk"))
    for original in preceding:
        reference = _el(settlement, "ram:InvoiceReferencedDocument")
        _el(reference, "ram:IssuerAssignedID", original.number)
        _date(reference, "ram:FormattedIssueDateTime", original.issue_date, qualified=True)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
