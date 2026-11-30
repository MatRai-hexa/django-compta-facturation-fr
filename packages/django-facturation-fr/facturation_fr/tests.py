"""Tests de la facturation, indépendants de tout projet hôte."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal as D
import io
import shutil
import tempfile

import facturx
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from lxml import etree
from pypdf import PdfReader

from . import api
from .amounts import Allowance, Item, compute, split_ttc
from .models import Invoice, InvoicingSettings

MEDIA = tempfile.mkdtemp(prefix="test-factures-")
NS = {"rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
      "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"}


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def configure_seller(**extra):
    s = InvoicingSettings.get()
    for key, value in {"seller_name": "Atelier Dupont", "seller_legal_form": "SAS", "seller_capital": "10 000 €",
                       "seller_address": "12 rue des Lilas", "seller_postal_code": "69001", "seller_city": "Lyon",
                       "seller_siret": "12345678900011", "seller_vat_number": "FR32123456789",
                       "seller_rcs": "RCS Lyon 123 456 789", "seller_email": "contact@dupont.example", **extra}.items():
        setattr(s, key, value)
    s.save()


CUSTOMER = api.Buyer("Camille Martin", "1 rue de la Paix", "75002", "Paris", email="camille@example.com")
COMPANY = api.Buyer("Société Martin SARL", "5 avenue Foch", "75016", "Paris", siren="987654321",
                    vat_number="FR12987654321", reference="CMD-42")


def basket():
    return ([Item("T-shirt", 2, D("25.00")), Item("Livre", 1, D("18.00"), D("0.0550")), Item("Port", 1, D("4.90"))],
            [Allowance("Code DIX", D("5.00")), Allowance("Code DIX", D("1.80"), D("0.0550"))])


def xml_of(invoice):
    _, xml = facturx.get_xml_from_pdf(invoice.pdf.read(), check_xsd=True)
    invoice.pdf.seek(0)
    return etree.fromstring(xml)


class AmountsTest(SimpleTestCase):
    def test_ttc_split_matches_accounting_and_br_co_17(self):
        for rate in ("0.2000", "0.1000", "0.0550", "0.0210"):
            for cents in range(1, 20001, 7):
                ttc = D(cents) / 100
                base, vat = split_ttc(ttc, D(rate))
                self.assertEqual(base + vat, ttc)
                self.assertEqual(base, (ttc / (1 + D(rate))).quantize(D("0.01"), rounding=ROUND_HALF_UP))
                self.assertLessEqual(abs(vat - (base * D(rate)).quantize(D("0.01"), rounding=ROUND_HALF_UP)), D("0.01"))

    def test_ttc_basket_with_allowances(self):
        result = compute(*basket())
        self.assertEqual(result.payable, D("66.10"))  # 50 + 18 + 4,90 - 6,80 : exactement le prix payé
        self.assertEqual([(r["rate"], r["base"], r["vat"]) for r in result.vat],
                         [(D("0.2000"), D("41.58"), D("8.32")), (D("0.0550"), D("15.36"), D("0.84"))])
        # BR-CO-13 / BR-CO-10 : base = lignes − remises, cohérence des totaux
        self.assertEqual(result.lines_total - result.allowances_total, result.total_ht)
        self.assertEqual(sum((l["net_amount"] for l in result.lines), D("0")), result.lines_total)

    def test_ht_prices(self):
        result = compute([Item("Prestation", 3, D("33.33"))], prices_include_tax=False)
        self.assertEqual((result.total_ht, result.total_vat, result.total_ttc), (D("99.99"), D("20.00"), D("119.99")))


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class IssueTest(TestCase):
    def setUp(self):
        configure_seller()

    def test_numbering_is_continuous_per_series_and_year(self):
        numbers = [api.issue_invoice(f"k{i}", CUSTOMER, [Item("A", 1, D("10"))], issue_date=date(2026, 3, i + 1)).number
                   for i in range(3)]
        self.assertEqual(numbers, ["F2026-00001", "F2026-00002", "F2026-00003"])
        nxt = api.issue_invoice("k-2027", CUSTOMER, [Item("A", 1, D("10"))], issue_date=date(2027, 1, 2))
        self.assertEqual(nxt.number, "F2027-00001")
        credit = api.credit_invoice("k0:credit", Invoice.objects.get(key="k0"))
        self.assertTrue(credit.number.startswith("AV"))

    def test_same_key_returns_the_same_invoice(self):
        first = api.issue_invoice("order:1", CUSTOMER, [Item("A", 1, D("10"))])
        second = api.issue_invoice("order:1", CUSTOMER, [Item("B", 9, D("99"))])
        self.assertEqual((first.pk, Invoice.objects.count()), (second.pk, 1))

    def test_issued_invoice_is_immutable(self):
        invoice = api.issue_invoice("order:1", CUSTOMER, [Item("A", 1, D("10"))])
        invoice.buyer_name = "Autre"
        with self.assertRaises(ValidationError):
            invoice.save()
        with self.assertRaises(ValidationError):
            invoice.delete()
        line = invoice.lines.get()
        line.net_amount = D("1")
        with self.assertRaises(ValidationError):
            line.save()

    def test_incomplete_seller_is_refused(self):
        InvoicingSettings.objects.filter(pk=1).update(seller_siret="", seller_city="")
        with self.assertRaisesMessage(api.InvoicingError, "ville, SIREN"):
            api.issue_invoice("x", CUSTOMER, [Item("A", 1, D("10"))])
        configure_seller(seller_vat_number="")
        with self.assertRaisesMessage(api.InvoicingError, "TVA intracommunautaire"):
            api.issue_invoice("x", CUSTOMER, [Item("A", 1, D("10"))])

    def test_vat_exempt_seller(self):
        configure_seller(seller_vat_number="", vat_exemption="TVA non applicable, art. 293 B du CGI")
        invoice = api.issue_invoice("x", CUSTOMER, [Item("Atelier", 1, D("40"), D("0"))])
        tax = xml_of(invoice).find(".//ram:ApplicableHeaderTradeSettlement/ram:ApplicableTradeTax", NS)
        self.assertEqual(tax.findtext("ram:CategoryCode", namespaces=NS), "E")
        self.assertEqual(tax.findtext("ram:ExemptionReason", namespaces=NS), "TVA non applicable, art. 293 B du CGI")

    def test_credit_note_cancels_exactly(self):
        items, allowances = basket()
        invoice = api.issue_invoice("order:9", COMPANY, items, allowances, paid_at=date(2026, 10, 2))
        credit = api.credit_invoice("order:9:credit", invoice, reason="Retour du colis")
        self.assertEqual((credit.total_ht, credit.total_vat, credit.total_ttc), (invoice.total_ht, invoice.total_vat, invoice.total_ttc))
        self.assertEqual(credit.vat_breakdown, invoice.vat_breakdown)
        self.assertEqual(credit.credited_invoice, invoice)
        root = xml_of(credit)
        self.assertEqual(root.findtext(".//rsm:ExchangedDocument/ram:TypeCode", namespaces=NS), "381")
        self.assertEqual(root.findtext(".//ram:InvoiceReferencedDocument/ram:IssuerAssignedID", namespaces=NS), invoice.number)
        with self.assertRaises(api.InvoicingError):
            api.credit_invoice("again", credit)


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class FacturxTest(TestCase):
    def setUp(self):
        configure_seller()
        items, allowances = basket()
        self.invoice = api.issue_invoice("order:42", COMPANY, items, allowances, sale_date=date(2026, 10, 1),
                                         paid_at=date(2026, 10, 2), payment_method="Carte bancaire")

    def test_xml_is_en16931_and_matches_the_invoice(self):
        root = xml_of(self.invoice)
        self.assertEqual(facturx.get_level(root), "en16931")
        text = lambda path: root.findtext(path, namespaces=NS)  # noqa: E731
        self.assertEqual(text(".//rsm:ExchangedDocument/ram:ID"), self.invoice.number)
        self.assertEqual(text(".//ram:SellerTradeParty/ram:SpecifiedLegalOrganization/ram:ID"), "123456789")
        self.assertEqual(text(".//ram:SellerTradeParty/ram:SpecifiedTaxRegistration/ram:ID"), "FR32123456789")
        self.assertEqual(text(".//ram:BuyerTradeParty/ram:SpecifiedLegalOrganization/ram:ID"), "987654321")
        summation = ".//ram:SpecifiedTradeSettlementHeaderMonetarySummation/"
        self.assertEqual(text(summation + "ram:GrandTotalAmount"), "66.10")
        self.assertEqual(text(summation + "ram:TaxBasisTotalAmount"), "56.94")
        self.assertEqual(text(summation + "ram:AllowanceTotalAmount"), "5.88")
        self.assertEqual(text(summation + "ram:DuePayableAmount"), "0.00")
        notes = {n.findtext("ram:SubjectCode", namespaces=NS) for n in root.iterfind(".//ram:IncludedNote", NS)}
        self.assertTrue({"REG", "PMD", "PMT", "AAB"} <= notes)  # mentions obligatoires entre professionnels

    def test_unpaid_invoice_has_payment_terms(self):
        invoice = api.issue_invoice("cod:1", CUSTOMER, [Item("A", 1, D("10"))], payment_terms="À régler à la livraison.")
        root = xml_of(invoice)
        self.assertEqual(root.findtext(".//ram:SpecifiedTradePaymentTerms/ram:Description", namespaces=NS),
                         "À régler à la livraison.")
        self.assertEqual(root.findtext(".//ram:DuePayableAmount", namespaces=NS), "10.00")
        notes = {n.findtext("ram:SubjectCode", namespaces=NS) for n in root.iterfind(".//ram:IncludedNote", NS)}
        self.assertNotIn("PMD", notes)  # particulier : pas de pénalités professionnelles

    def test_pdf_a3_requirements(self):
        data = self.invoice.pdf.read()
        reader = PdfReader(io.BytesIO(data))
        root = reader.trailer["/Root"]
        self.assertIn("/OutputIntents", root)
        self.assertIn(b"pdfaid:part>3<", root["/Metadata"].get_object().get_data())
        for page in reader.pages:
            for font in page["/Resources"]["/Font"].values():
                descriptor = font.get_object()["/FontDescriptor"].get_object()
                self.assertIn("/FontFile2", descriptor)  # police intégrée
        import hashlib
        self.assertEqual(hashlib.sha256(data).hexdigest(), self.invoice.pdf_sha256)
        text = reader.pages[0].extract_text()
        for expected in ("Facture F2026-00001", "Société Martin SARL", "SIREN : 987654321", "Total TTC", "66,10 €",
                         "Facture acquittée le 02/10/2026", "Nature des opérations", "Indemnité forfaitaire"):
            self.assertIn(expected, text)


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class ViewsTest(TestCase):
    def setUp(self):
        configure_seller()
        self.invoice = api.issue_invoice("order:1", CUSTOMER, [Item("Vase", 1, D("30"))])
        self.user = get_user_model().objects.create_user(username="c@x.fr", email="c@x.fr", password="x" * 12)

    def login(self, *codenames):
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label="invoicing", codename__in=codenames))
        self.client.force_login(self.user)

    def test_staff_pages(self):
        self.login("view_invoice", "add_invoice", "change_invoicingsettings")
        self.assertContains(self.client.get(reverse("invoicing:list")), self.invoice.number)
        self.assertContains(self.client.get(reverse("invoicing:detail", args=[self.invoice.pk])), "Camille Martin")
        pdf = self.client.get(reverse("invoicing:pdf", args=[self.invoice.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertContains(self.client.get(reverse("invoicing:settings")), "Paramètres de facturation")
        response = self.client.post(reverse("invoicing:credit", args=[self.invoice.pk]), {"reason": "Erreur"})
        credit = Invoice.objects.get(kind=Invoice.Kind.CREDIT_NOTE)
        self.assertRedirects(response, reverse("invoicing:detail", args=[credit.pk]))
        self.client.post(reverse("invoicing:credit", args=[self.invoice.pk]))
        self.assertEqual(Invoice.objects.filter(kind=Invoice.Kind.CREDIT_NOTE).count(), 1)

    def test_permissions(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("invoicing:list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoicing:pdf", args=[self.invoice.pk])).status_code, 403)

    def test_public_link(self):
        response = self.client.get(reverse("invoicing:public_pdf", args=[self.invoice.public_token]))
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(self.client.get(reverse("invoicing:public_pdf", args=["mauvais-jeton"])).status_code, 404)


SELLER_FROM_PROJECT = {"name": "Boutique", "siret": "12345678900011", "siren": "123456789", "address": "1 rue",
                       "postal_code": "69001", "city": "Lyon", "vat_number": "FR32123456789"}


def project_seller():
    return SELLER_FROM_PROJECT


@override_settings(INVOICING={"SELLER": "facturation_fr.tests.project_seller"})
class SellerSourceTest(TestCase):
    def test_project_values_by_default(self):
        from . import conf
        self.assertEqual(conf.seller()["siren"], "123456789")

    def test_siret_entered_in_settings_drives_the_siren(self):
        from . import conf
        InvoicingSettings.objects.update_or_create(pk=1, defaults={"seller_siret": "73282932000074"})
        self.assertEqual((conf.seller()["siret"], conf.seller()["siren"]), ("73282932000074", "732829320"))


# === Factures en devise et en langue étrangère (0.4.0) ===

from . import i18n  # noqa: E402

EXPORT = api.Buyer("Minera Andes SpA", "Av. Apoquindo 3000", "7550000", "Santiago", country="CL",
                   reference="PO-7788")
GERMAN = api.Buyer("Bergbau Technik GmbH", "Hauptstraße 5", "44135", "Dortmund", country="DE",
                   vat_number="DE123456789")


def pdf_text(invoice):
    text = "\n".join(page.extract_text() for page in PdfReader(invoice.pdf).pages)
    invoice.pdf.seek(0)
    return text


class FormatTest(SimpleTestCase):
    def test_money_by_language(self):
        self.assertEqual(i18n.money(D("1234.5"), "EUR", "fr"), "1 234,50 €")
        self.assertEqual(i18n.money(D("1234.5"), "EUR", "es"), "1.234,50 €")
        self.assertEqual(i18n.money(D("1234.5"), "USD", "en"), "$1,234.50")
        self.assertEqual(i18n.money(D("-12"), "GBP", "en"), "-£12.00")
        self.assertEqual(i18n.money(D("1500000"), "CLP", "en"), "1,500,000.00 CLP")
        self.assertEqual(i18n.money(D("10"), "USD", "fr"), "10,00 $")

    def test_dates_and_rates(self):
        self.assertEqual(i18n.day(date(2026, 11, 2), "en"), "2 Nov 2026")
        self.assertEqual(i18n.day(date(2026, 11, 2), "es"), "02/11/2026")
        self.assertEqual(i18n.percent(D("0.055"), "en"), "5.5 %")
        self.assertEqual(i18n.percent(D("0.055"), "fr"), "5,5 %")


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class InternationalTest(TestCase):
    def setUp(self):
        configure_seller()

    def test_export_in_dollars_and_english(self):
        invoice = api.issue_invoice("exp:1", EXPORT, [Item("Hydraulic hose 12 m", 4, D("129.60"), D("0"))],
                                    prices_include_tax=False, currency="usd", language="en", zero_vat_category="G",
                                    issue_date=date(2026, 11, 2), due_date=date(2026, 12, 2))
        self.assertEqual((invoice.currency, invoice.language, invoice.total_ttc), ("USD", "en", D("518.40")))
        root = xml_of(invoice)
        text = lambda path: root.findtext(path, namespaces=NS)  # noqa: E731
        self.assertEqual(text(".//ram:InvoiceCurrencyCode"), "USD")
        self.assertIsNone(root.find(".//ram:TaxCurrencyCode", NS))  # pas de TVA : rien à convertir
        tax = ".//ram:ApplicableHeaderTradeSettlement/ram:ApplicableTradeTax/"
        self.assertEqual(text(tax + "ram:CategoryCode"), "G")
        self.assertEqual(text(tax + "ram:ExemptionReasonCode"), "VATEX-EU-G")
        self.assertEqual(text(".//ram:IncludedSupplyChainTradeLineItem//ram:CategoryCode"), "G")
        content = pdf_text(invoice)
        for expected in ("Invoice F2026-00001", "Hydraulic hose 12 m", "$518.40", "Due date: 2 Dec 2026",
                         "export of goods outside the EU", "Your reference: PO-7788"):
            self.assertIn(expected, content)
        self.assertNotIn("€", content.replace("10 000 €", ""))  # seul le capital (saisi tel quel) est en euros

    def test_vat_in_foreign_currency_is_also_given_in_euros(self):
        items = [Item("Maintenance kit", 1, D("1000.00"), D("0.2000"))]
        with self.assertRaisesMessage(api.InvoicingError, "le cours"):
            api.issue_invoice("usd:1", COMPANY, items, prices_include_tax=False, currency="USD")
        invoice = api.issue_invoice("usd:1", COMPANY, items, prices_include_tax=False, currency="USD",
                                    exchange_rate=D("1.08"))
        self.assertEqual((invoice.total_vat, invoice.total_vat_eur), (D("200.00"), D("185.19")))
        root = xml_of(invoice)
        self.assertEqual(root.findtext(".//ram:TaxCurrencyCode", namespaces=NS), "EUR")
        totals = {t.get("currencyID"): t.text for t in root.iterfind(".//ram:TaxTotalAmount", NS)}
        self.assertEqual(totals, {"USD": "200.00", "EUR": "185.19"})
        self.assertIn("TVA en euros : 185,19 € (cours : 1 EUR = 1,08 USD)", pdf_text(invoice))

    def test_intra_community_supply(self):
        with self.assertRaisesMessage(api.InvoicingError, "n° de TVA du client"):
            api.issue_invoice("ic:0", EXPORT, [Item("Pump", 1, D("500"), D("0"))], prices_include_tax=False,
                              zero_vat_category="K")
        invoice = api.issue_invoice("ic:1", GERMAN, [Item("Pump", 1, D("500"), D("0"))], prices_include_tax=False,
                                    zero_vat_category="K", language="en", issue_date=date(2026, 11, 3))
        root = xml_of(invoice)
        self.assertEqual(root.findtext(".//ram:ShipToTradeParty//ram:CountryID", namespaces=NS), "DE")
        self.assertEqual(root.findtext(".//ram:ActualDeliverySupplyChainEvent//udt:DateTimeString",
                                       namespaces={**NS, "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100"}),
                         "20261103")
        self.assertEqual(root.findtext(".//ram:ExemptionReasonCode", namespaces=NS), "VATEX-EU-IC")

    def test_spanish_document_and_credit_note_follow_the_invoice(self):
        invoice = api.issue_invoice("es:1", COMPANY, [Item("Servicio técnico", 10, D("123.45"))],
                                    prices_include_tax=False, language="es", issue_date=date(2026, 11, 4))
        content = pdf_text(invoice)
        self.assertIn("Factura F2026-00001", content)
        self.assertIn("1.481,40 €", content)  # 1 234,50 + 20 %
        self.assertIn("Indemnización fija por gastos de cobro", content)
        credit = api.credit_invoice("es:1:credit", invoice, reason="Error")
        self.assertEqual((credit.language, credit.currency), ("es", "EUR"))
        self.assertIn("Factura rectificativa", pdf_text(credit))
        self.assertTrue(credit.note.startswith("Rectificación de la factura F2026-00001 del 04/11/2026"))

    def test_foreign_currency_credit_note_keeps_the_rate(self):
        invoice = api.issue_invoice("gbp:1", COMPANY, [Item("Spare parts", 2, D("50"), D("0.2000"))],
                                    prices_include_tax=False, currency="GBP", exchange_rate=D("0.85"), language="en")
        credit = api.credit_invoice("gbp:1:credit", invoice)
        self.assertEqual((credit.currency, credit.tax_exchange_rate, credit.total_vat_eur),
                         ("GBP", D("0.85000000"), invoice.total_vat_eur))
        self.assertIn("Credit note", pdf_text(credit))

    def test_invalid_values_are_refused(self):
        for kwargs, message in [({"language": "de"}, "Langue"), ({"currency": "EURO"}, "Devise"),
                                ({"zero_vat_category": "Z"}, "Catégorie")]:
            with self.assertRaisesMessage(api.InvoicingError, message):
                api.issue_invoice("bad", COMPANY, [Item("A", 1, D("10"), D("0"))], **kwargs)
        self.assertFalse(Invoice.objects.exists())

    def test_french_invoice_is_unchanged(self):
        invoice = api.issue_invoice("fr:1", COMPANY, [Item("Atelier", 1, D("60"))])
        root = xml_of(invoice)
        self.assertIsNone(root.find(".//ram:TaxCurrencyCode", NS))
        self.assertEqual(root.findtext(".//ram:InvoiceCurrencyCode", namespaces=NS), "EUR")
        content = pdf_text(invoice)
        self.assertIn("Facture F2026-00001", content)
        self.assertIn("Indemnité forfaitaire pour frais de recouvrement : 40 €.", content)
