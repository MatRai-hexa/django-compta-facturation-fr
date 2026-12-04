"""
API publique de la facturation.

    from facturation_fr import api

    invoice = api.issue_invoice(
        key="order:42", buyer=api.Buyer("Camille Martin", "1 rue de la Paix", "75002", "Paris", email="c@ex.fr"),
        items=[api.Item("T-shirt", 2, Decimal("25.00"))],          # prix TTC par défaut ; nature="services" au besoin
        allowances=[api.Allowance("Code BIENVENUE", Decimal("5.00"))],
        paid_at=day, payment_method="Carte bancaire", document=("order", 42))
    api.credit_invoice("order:42:refund", invoice, reason="Remboursement")

Chaque émission porte une clé unique : la rejouer renvoie la facture déjà émise.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_type, timedelta
from decimal import ROUND_HALF_UP, Decimal
import hashlib
import logging

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import conf, i18n
from .amounts import Allowance, Comment, Computed, Item, compute
from .models import Invoice, InvoiceLine, InvoicePayment, InvoiceSequence, InvoicingSettings, Transmission

logger = logging.getLogger(__name__)

__all__ = ["Allowance", "Buyer", "Comment", "InvoicingError", "Item", "credit_invoice", "deposit_available",
           "invoices_for", "issue_invoice"]


class InvoicingError(Exception):
    pass


@dataclass
class Buyer:
    name: str
    address: str = ""
    postal_code: str = ""
    city: str = ""
    country: str = "FR"
    email: str = ""
    siren: str = ""
    vat_number: str = ""
    reference: str = ""
    delivery_address: str = ""


def _next_number(prefix: str, day: date_type) -> str:
    sequence, _ = InvoiceSequence.objects.get_or_create(prefix=prefix, year=day.year)
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    latest = (Invoice.objects.filter(number__startswith=f"{prefix}{day.year}-").order_by("-issue_date", "-pk").first())
    if latest is not None and day < latest.issue_date:
        raise InvoicingError(f"Numérotation chronologique : la facture {latest.number} est datée du "
                             f"{latest.issue_date:%d/%m/%Y}, une facture suivante ne peut pas être datée du {day:%d/%m/%Y}.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    return f"{prefix}{day.year}-{sequence.last_number:05d}"


INDIVIDUAL_FORMS = ("ei", "eirl", "entrepreneur individuel", "micro-entrepreneur", "micro entrepreneur",
                    "auto-entrepreneur", "auto entrepreneur", "profession libérale")


def _missing_seller_fields(seller: dict) -> list[str]:
    labels = {"name": "raison sociale", "address": "adresse", "postal_code": "code postal", "city": "ville",
              "siren": "SIREN (ou SIRET)", "legal_form": "forme juridique (« EI » pour un entrepreneur individuel)"}
    missing = [label for key, label in labels.items() if not seller.get(key)]
    form = (seller.get("legal_form") or "").strip().lower()
    if form and form not in INDIVIDUAL_FORMS:  # société : capital et immatriculation (art. R123-237 du code de commerce)
        missing += [label for key, label in (("capital", "capital social"), ("rcs", "RCS")) if not seller.get(key)]
    return missing


def _check_rates(amounts, kind):
    """Taux de TVA admis (hors avoir, qui reprend ceux de la facture annulée)."""
    allowed = conf.vat_rates()
    unknown = sorted({row["rate"] for row in amounts.vat if Decimal(row["rate"]).quantize(Decimal("0.0001")) not in allowed})
    if unknown and kind != Invoice.Kind.CREDIT_NOTE:
        raise InvoicingError("Taux de TVA inconnu : " + ", ".join(f"{Decimal(r) * 100:.2f} %".replace(".", ",") for r in unknown)
                             + " (taux admis : " + ", ".join(f"{r * 100:.2f}".replace(".", ",") for r in sorted(allowed))
                             + " % ; réglage INVOICING[\"VAT_RATES\"]).")


def _end_of_month(day: date_type) -> date_type:
    return ((day.replace(day=28) + timedelta(days=4)).replace(day=1)) - timedelta(days=1)


def _check_payment_terms(buyer, issue_date, due_date, kind):
    """Échéance entre professionnels : au plus 60 jours après l'émission, ou 45 jours fin de mois (art. L441-10)."""
    if due_date is None or kind == Invoice.Kind.CREDIT_NOTE:
        return
    if due_date < issue_date:
        raise InvoicingError("L'échéance précède la date d'émission.")
    if (buyer.siren or buyer.vat_number) and due_date > max(issue_date + timedelta(days=60),
                                                            _end_of_month(issue_date + timedelta(days=45))):
        raise InvoicingError(f"Échéance au {due_date:%d/%m/%Y} : entre professionnels, le délai de paiement ne dépasse pas "
                             "60 jours après l'émission (ou 45 jours fin de mois), art. L441-10 du code de commerce.")


def _attach_pdf(invoice):
    from .document import build_facturx_pdf

    content = build_facturx_pdf(invoice)
    invoice.pdf.save(f"{invoice.number}.pdf", ContentFile(content), save=False)
    invoice.pdf_sha256 = hashlib.sha256(content).hexdigest()
    invoice.save(update_fields=["pdf", "pdf_sha256"])


def issue_invoice(key: str, buyer: Buyer, items: list[Item], allowances: list[Allowance] = (), *,
                  prices_include_tax: bool = True, issue_date: date_type | None = None, sale_date: date_type | None = None,
                  due_date: date_type | None = None, paid_at: date_type | None = None, payment_method: str = "",
                  payment_terms: str = "", note: str = "", document=None, kind=Invoice.Kind.INVOICE,
                  credited_invoice: Invoice | None = None, currency: str = "EUR", language: str = "fr",
                  exchange_rate: Decimal | None = None, zero_vat_category: str = "",
                  vat_exemption: str = "", deposit: bool = False, deposits: list[Invoice] = ()) -> Invoice:
    """
    Émet une facture : numéro, vendeur figé, montants, PDF Factur-X. Idempotent par `key`.

    - `currency` : devise de la facture (code ISO 4217) ; tous les montants passés sont dans cette devise.
    - `language` : langue du PDF (fr, en, es).
    - `exchange_rate` : 1 EUR = `exchange_rate` unités de la devise ; obligatoire pour une facture en devise
      qui porte de la TVA, la TVA étant alors aussi indiquée en euros (BT-6 / BT-111 du XML).
    - `zero_vat_category` : catégorie des lignes sans TVA — G export hors UE, K livraison intracommunautaire,
      AE autoliquidation, O hors champ ; vide : exonération (E) avec le motif des paramètres.
    - `vat_exemption` : motif imprimé et transmis ; par défaut, celui de la catégorie dans la langue du document.
    - `items` peut mêler des `Comment` (titres de chapitre, textes sans montant) aux `Item` : ils gardent leur
      place à l'impression et restent hors des totaux.
    - `deposit=True` : facture d'acompte (type 386 du Factur-X), à déduire plus tard de la facture finale.
    - `deposits` : factures d'acompte à déduire de celle-ci ; chacune ajoute en fin de facture une ligne de
      déduction par ligne de l'acompte (quantité −1, même taux de TVA) et sa référence (BT-25).
    """
    existing = Invoice.objects.filter(key=key).first()
    if existing:
        return existing
    priced, comments = _split_comments(items)
    if not priced:
        raise InvoicingError("Une facture comporte au moins une ligne.")
    deposits = list(deposits or ())
    if deposits and (deposit or kind != Invoice.Kind.INVOICE):
        raise InvoicingError("Seule une facture finale déduit des acomptes.")
    priced += _deduction_items(deposits, currency, language, prices_include_tax)
    amounts = compute(priced, list(allowances), prices_include_tax=prices_include_tax)
    if deposits and any(Decimal(row["base"]) < 0 for row in amounts.vat):
        raise InvoicingError("Les acomptes déduits dépassent le montant facturé à l'un des taux de TVA : "
                             "déduisez-les sur une facture plus importante.")
    return _store(key, buyer, amounts, prices_include_tax=prices_include_tax, issue_date=issue_date, sale_date=sale_date,
                  due_date=due_date, paid_at=paid_at, payment_method=payment_method, payment_terms=payment_terms,
                  note=note, document=document, kind=kind, credited_invoice=credited_invoice, currency=currency,
                  language=language, exchange_rate=exchange_rate, zero_vat_category=zero_vat_category,
                  vat_exemption=vat_exemption, comments=comments, is_deposit=deposit, deposits=deposits)


def _split_comments(items) -> tuple[list[Item], list[dict]]:
    """Sépare les lignes facturées des commentaires ; position d'un commentaire = lignes facturées qui le précèdent."""
    priced, comments = [], []
    for item in items:
        if isinstance(item, Comment):
            text = str(item.text or "").strip()
            if text:
                comments.append({"position": len(priced), "text": text[:2000], "title": bool(item.title)})
        else:
            priced.append(item)
    return priced, comments


def deposit_available(invoice: Invoice) -> bool:
    """
    Facture d'acompte encore à déduire : ni annulée par un avoir, ni déduite d'une facture finale encore valable
    (une facture finale annulée par un avoir rend ses acomptes de nouveau déductibles).
    """
    if not invoice.is_deposit or invoice.is_credit_note:
        return False
    if sum((c.total_ttc for c in invoice.credit_notes.all()), Decimal("0")) >= invoice.total_ttc:
        return False
    for final in invoice.deducted_by.all():
        if sum((c.total_ttc for c in final.credit_notes.all()), Decimal("0")) < final.total_ttc:
            return False
    return True


def _deduction_items(deposits, currency, language, prices_include_tax) -> list[Item]:
    """Lignes de déduction des acomptes : une par ligne de chaque facture d'acompte, en négatif, même taux."""
    result = []
    for deposit in deposits:
        if not deposit_available(deposit):
            raise InvoicingError(f"{deposit} n'est pas une facture d'acompte à déduire (déjà déduite ou annulée).")
        if (deposit.currency or "EUR").upper() != (currency or "EUR").upper():
            raise InvoicingError(f"{deposit} est en {deposit.currency} : elle se déduit d'une facture de la même devise.")
        text = i18n.label("deposit_deduction", language, number=deposit.number,
                          date=i18n.day(deposit.issue_date, language))
        vat_by_rate = {Decimal(row["rate"]).quantize(Decimal("0.0001")): row for row in deposit.vat_breakdown}
        for line in deposit.lines.all():
            amount = line.net_amount
            if prices_include_tax:  # part TTC de la ligne : base + TVA de son taux au prorata
                row = vat_by_rate.get(Decimal(line.vat_rate).quantize(Decimal("0.0001")))
                if row and Decimal(row["base"]):
                    amount += (Decimal(row["vat"]) * line.net_amount / Decimal(row["base"])).quantize(Decimal("0.01"))
            result.append(Item(text, Decimal("-1"), amount, line.vat_rate, unit=line.unit, nature=line.nature))
    return result


def _check_international(buyer, amounts, currency, language, exchange_rate, zero_vat_category, vat_exemption):
    """Contrôles de la devise, de la langue et de la catégorie de TVA ; renvoie les valeurs à enregistrer."""
    currency = (currency or "EUR").upper()
    try:
        from iso4217 import Currency

        Currency(currency)
    except (ImportError, ValueError):
        if not (len(currency) == 3 and currency.isalpha()):
            raise InvoicingError(f"Devise inconnue : {currency} (code ISO 4217 attendu).")
    if language not in dict(i18n.LANGUAGES):
        raise InvoicingError(f"Langue non prise en charge : {language} (fr, en ou es).")
    rate = Decimal(str(exchange_rate)) if exchange_rate is not None else None
    vat_eur = None
    if currency != "EUR" and amounts.total_vat:
        if not rate or rate <= 0:
            raise InvoicingError(f"Facture en {currency} avec TVA : le cours (1 EUR = … {currency}) est obligatoire, "
                                 "la TVA devant aussi être indiquée en euros.")
        vat_eur = (amounts.total_vat / rate).quantize(Decimal("0.01"), ROUND_HALF_UP)
    category = (zero_vat_category or "").upper()
    if category and category not in i18n.EXEMPTIONS:
        raise InvoicingError(f"Catégorie de TVA inconnue : {category} (G, K, AE ou O).")
    has_zero = any(not Decimal(line["vat_rate"]) for line in amounts.lines)
    if category in ("K", "AE") and has_zero and not buyer.vat_number:
        raise InvoicingError("Livraison intracommunautaire ou autoliquidation : le n° de TVA du client est obligatoire.")
    if category and has_zero and not vat_exemption:
        vat_exemption = i18n.EXEMPTIONS[category][1][i18n.lang_of(language)]
    return currency, rate if currency != "EUR" else None, vat_eur, category if has_zero else "", vat_exemption


def _store(key, buyer, amounts, *, prices_include_tax, issue_date, sale_date, due_date, paid_at, payment_method,
           payment_terms, note, document, kind, credited_invoice, currency="EUR", language="fr", exchange_rate=None,
           zero_vat_category="", vat_exemption="", comments=(), is_deposit=False, deposits=()):
    currency, exchange_rate, vat_eur, zero_vat_category, vat_exemption = _check_international(
        buyer, amounts, currency, language, exchange_rate, zero_vat_category, vat_exemption)
    if kind != Invoice.Kind.CREDIT_NOTE and amounts.total_ttc < 0:
        raise InvoicingError("Le total d'une facture n'est pas négatif : émettre un avoir.")
    _check_rates(amounts, kind)
    settings = InvoicingSettings.get()
    day = issue_date or timezone.localdate()
    _check_payment_terms(buyer, day, due_date, kind)
    if kind != Invoice.Kind.CREDIT_NOTE and any(not Decimal(row["rate"]) for row in amounts.vat) \
            and not (vat_exemption or settings.vat_exemption):
        raise InvoicingError("TVA à 0 % : indiquer le motif d'exonération (ex. « TVA non applicable, art. 293 B du CGI » dans "
                             "les paramètres, ou `vat_exemption` / `zero_vat_category` sur la facture).")
    seller = conf.seller()
    missing = _missing_seller_fields(seller)
    if amounts.total_vat and not seller.get("vat_number"):
        missing.append("n° de TVA intracommunautaire (obligatoire dès qu'une facture comporte de la TVA)")
    if missing:
        raise InvoicingError("Identité du vendeur incomplète : " + ", ".join(missing) + " (paramètres de facturation).")
    default_nature = "services" if settings.operation_category == "services" else "goods"
    document_type, document_id = document or ("", "")
    try:
        with transaction.atomic():
            prefix = settings.credit_note_prefix if kind == Invoice.Kind.CREDIT_NOTE else settings.invoice_prefix
            invoice = Invoice.objects.create(
                key=key, kind=kind, number=_next_number(prefix, day), issue_date=day, sale_date=sale_date,
                due_date=due_date, seller=seller, currency=currency, language=language,
                tax_exchange_rate=exchange_rate, total_vat_eur=vat_eur, zero_vat_category=zero_vat_category,
                vat_exemption=vat_exemption[:250],
                buyer_name=buyer.name[:160], buyer_address=buyer.address[:200], buyer_postal_code=buyer.postal_code[:12],
                buyer_city=buyer.city[:100], buyer_country=(buyer.country or "FR")[:2].upper(), buyer_email=buyer.email,
                buyer_siren=buyer.siren[:9], buyer_vat_number=buyer.vat_number[:20], buyer_reference=buyer.reference[:60],
                delivery_address=buyer.delivery_address[:300], prices_include_tax=prices_include_tax,
                lines_total=amounts.lines_total, allowances=[{**a, "amount": str(a["amount"]), "vat_rate": str(a["vat_rate"])}
                                                              for a in amounts.allowances],
                allowances_total=amounts.allowances_total,
                vat_breakdown=[{k: str(v) for k, v in row.items()} for row in amounts.vat],
                total_ht=amounts.total_ht, total_vat=amounts.total_vat, total_ttc=amounts.total_ttc,
                payment_terms=payment_terms[:200], paid_at=paid_at, payment_method=payment_method[:60],
                credited_invoice=credited_invoice, note=note, is_deposit=bool(is_deposit), comments=list(comments or []),
                document_type=document_type or "", document_id=str(document_id or ""))
            InvoiceLine.objects.bulk_create([
                InvoiceLine(invoice=invoice, position=i, description=line["description"][:300], quantity=line["quantity"],
                            unit=line["unit"], net_price=line["net_price"], net_amount=line["net_amount"],
                            vat_rate=line["vat_rate"], nature=line.get("nature") or default_nature)
                for i, line in enumerate(amounts.lines, start=1)])
            if deposits:
                invoice.deducted_deposits.set(deposits)
            if paid_at:  # facture émise déjà réglée : règlement unique, avant l'édition du document
                InvoicePayment.objects.create(invoice=invoice, key=f"{key}:payment", date=paid_at, amount=amounts.total_ttc,
                                              method=payment_method[:60])
            _attach_pdf(invoice)
    except IntegrityError:
        existing = Invoice.objects.filter(key=key).first()
        if existing:  # émise entre-temps par un autre processus
            return existing
        raise
    transaction.on_commit(lambda: conf.on_issued(invoice))
    logger.info("%s %s émise (%s %s)", invoice.kind_label, invoice.number, invoice.total_ttc, invoice.currency)
    return invoice


def credit_invoice(key: str, invoice: Invoice, reason: str = "", issue_date: date_type | None = None,
                   paid_at: date_type | None = None) -> Invoice:
    """Avoir total d'une facture : mêmes lignes et remises, référence à la facture d'origine."""
    if invoice.is_credit_note:
        raise InvoicingError("Un avoir ne s'annule pas par un avoir.")
    existing = Invoice.objects.filter(key=key).first()
    if existing:
        return existing
    with transaction.atomic():  # verrou : deux avoirs simultanés de la même facture ne passent pas ensemble
        Invoice.objects.select_for_update().get(pk=invoice.pk)
        return _credit_locked(key, invoice, reason, issue_date, paid_at)


def _credit_locked(key, invoice, reason, issue_date, paid_at):
    if invoice.credit_notes.exists():
        raise InvoicingError(f"{invoice} a déjà un avoir ({invoice.credit_notes.first().number}) : "
                             "une facture ne s'annule qu'une fois.")
    # Montants repris tels quels (et non recalculés) : l'avoir annule la facture au centime près
    amounts = Computed(
        lines=[{"description": l.description, "quantity": l.quantity, "unit": l.unit, "net_price": l.net_price,
                "net_amount": l.net_amount, "vat_rate": l.vat_rate, "nature": l.nature} for l in invoice.lines.all()],
        allowances=[{"label": a["label"], "amount": Decimal(a["amount"]), "vat_rate": Decimal(a["vat_rate"])}
                    for a in invoice.allowances],
        vat=[{k: Decimal(v) for k, v in row.items()} for row in invoice.vat_breakdown],
        lines_total=invoice.lines_total, allowances_total=invoice.allowances_total, total_ht=invoice.total_ht,
        total_vat=invoice.total_vat, total_ttc=invoice.total_ttc, payable=invoice.total_ttc)
    note = i18n.label("credit_of", invoice.language, number=invoice.number,
                      date=i18n.day(invoice.issue_date, invoice.language)) + (f" : {reason}" if reason else ".")
    buyer = Buyer(invoice.buyer_name, invoice.buyer_address, invoice.buyer_postal_code, invoice.buyer_city,
                  invoice.buyer_country, invoice.buyer_email, invoice.buyer_siren, invoice.buyer_vat_number,
                  invoice.buyer_reference, invoice.delivery_address)
    return _store(key, buyer, amounts, prices_include_tax=invoice.prices_include_tax, issue_date=issue_date,
                  sale_date=invoice.sale_date, due_date=None, paid_at=paid_at, payment_method=invoice.payment_method,
                  payment_terms="", note=note, document=(invoice.document_type, invoice.document_id),
                  kind=Invoice.Kind.CREDIT_NOTE, credited_invoice=invoice, currency=invoice.currency,
                  language=invoice.language, exchange_rate=invoice.tax_exchange_rate,
                  zero_vat_category=invoice.zero_vat_category, vat_exemption=invoice.vat_exemption,
                  comments=invoice.comments)


def record_payment(key: str, invoice: Invoice, amount: Decimal, day: date_type, method: str = "", reference: str = "") -> InvoicePayment:
    """
    Enregistre un règlement total ou partiel (TTC, devise de la facture). Idempotent par `key`.

    Le total reçu reste entre 0 et le total TTC : un règlement qui dépasserait le solde est refusé. Un montant négatif
    annule ou rembourse un règlement (jamais de suppression). Pour un avoir, le règlement est un remboursement du client.
    Le document émis ne change pas : l'état des règlements se lit sur `invoice.payments` et sur le relevé de règlements.
    """
    amount = Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not amount:
        raise InvoicingError("Le montant d'un règlement n'est pas nul.")
    if day is None:
        raise InvoicingError("La date du règlement est obligatoire.")
    with transaction.atomic():
        existing = InvoicePayment.objects.filter(key=key).first()
        if existing:
            return existing
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        received = invoice.paid_amount + amount
        if received < 0 or received > invoice.total_ttc:
            raise InvoicingError(f"Règlement de {amount} refusé : déjà réglé {invoice.paid_amount} sur {invoice.total_ttc} "
                                 f"(le total reçu doit rester entre 0 et le total de la facture).")
        payment = InvoicePayment.objects.create(invoice=invoice, key=key, date=day, amount=amount, method=method[:60],
                                                reference=reference[:120])
        Transmission.objects.filter(invoice=invoice).update(payment_reported=False)  # un règlement reste à transmettre
    transaction.on_commit(lambda: conf.on_payment(payment))
    logger.info("Règlement %s sur %s (%s %s)", amount, invoice.number, invoice.paid_amount + amount, invoice.currency)
    return payment


def invoices_for(document_type: str, document_id) -> list[Invoice]:
    return list(Invoice.objects.filter(document_type=document_type, document_id=str(document_id)).order_by("issue_date", "pk"))
