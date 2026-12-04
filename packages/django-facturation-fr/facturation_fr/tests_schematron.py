"""Contrôle schematron EN 16931 du XML Factur-X."""
from datetime import date
from decimal import Decimal as D
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import api, schematron
from .cii import build_cii
from .models import Invoice, InvoicingSettings
from .tests import COMPANY, CUSTOMER, MEDIA, configure_seller
from .tests_einvoicing import GERMAN, SWISS

DAY = date(2026, 3, 1)


def xml_of(invoice):
    return build_cii(Invoice.objects.get(pk=invoice.pk), InvoicingSettings.get())


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"SCHEMATRON": True})
class SchematronTest(TestCase):
    def setUp(self):
        configure_seller()
        self.invoice = api.issue_invoice("a", COMPANY, [api.Item("Prestation", 2, D("100.00")),
                                                        api.Item("Livre", 1, D("18.00"), D("0.055"))],
                                         [api.Allowance("Remise", D("5.00"))], prices_include_tax=False, issue_date=DAY,
                                         due_date=date(2026, 4, 1))

    def test_issued_invoice_passes(self):
        self.assertEqual(schematron.violations(xml_of(self.invoice)), [])
        self.assertTrue(schematron.check(xml_of(self.invoice)))

    def test_a_broken_business_rule_is_reported_by_its_code(self):
        xml = xml_of(self.invoice).decode().replace("<ram:GrandTotalAmount>", "<ram:GrandTotalAmount>9")
        errors = schematron.violations(xml)
        self.assertTrue(any("BR-CO-15" in e for e in errors), errors)  # total TTC ≠ HT + TVA
        with self.assertRaisesMessage(schematron.SchematronError, "BR-CO-15"):
            schematron.check(xml)

    def test_warnings_do_not_block(self):
        xml = xml_of(self.invoice)
        self.assertTrue(any(flag != "fatal" for flag, _ in schematron.findings(xml)))  # R008 : élément de livraison vide
        self.assertTrue(schematron.check(xml))

    def test_settings(self):
        xml = xml_of(self.invoice).decode().replace("<ram:GrandTotalAmount>", "<ram:GrandTotalAmount>9")
        with override_settings(INVOICING={"SCHEMATRON": False}):
            self.assertFalse(schematron.check(xml))  # désactivé : aucun contrôle
        with patch("facturation_fr.schematron.available", return_value=False):
            with self.assertRaisesMessage(schematron.SchematronError, "saxonche"):
                schematron.check(xml)  # obligatoire mais impossible
            with override_settings(INVOICING={"SCHEMATRON": "auto"}):
                self.assertFalse(schematron.check(xml))  # « auto » : continue sans contrôle

    def test_issue_is_blocked_by_a_schematron_violation(self):
        with patch("facturation_fr.document.schematron.violations_for_test", create=True), \
                patch("facturation_fr.schematron.findings", return_value=[("fatal", "[BR-X] règle simulée ()")]):
            with self.assertRaisesMessage(schematron.SchematronError, "BR-X"):
                api.issue_invoice("b", COMPANY, [api.Item("A", 1, D("10.00"))], issue_date=DAY)
        self.assertFalse(Invoice.objects.filter(key="b").exists())  # rien n'est émis


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"SCHEMATRON": True})
class InvoiceVariantsTest(TestCase):
    """Les variantes de factures de l'application respectent les règles métier."""

    def setUp(self):
        configure_seller()

    def check(self, invoice):
        self.assertEqual(schematron.violations(xml_of(invoice)), [], invoice.number)

    def test_franchise_seller_without_vat_number(self):
        configure_seller(seller_vat_number="", vat_exemption="TVA non applicable, art. 293 B du CGI")
        invoice = api.issue_invoice("f", CUSTOMER, [api.Item("Atelier", 1, D("40"), D("0"))], issue_date=DAY)
        self.assertIn(b'schemeID="FC"', xml_of(invoice))  # numéro fiscal du vendeur (BR-E-02)
        self.check(invoice)

    def test_export_intra_eu_and_reverse_charge(self):
        for key, buyer, category in (("g", SWISS, "G"), ("k", GERMAN, "K"), ("ae", GERMAN, "AE"), ("o", SWISS, "O")):
            self.check(api.issue_invoice(key, buyer, [api.Item("Lot", 2, D("50.00"), D("0"))], prices_include_tax=False,
                                         issue_date=DAY, sale_date=DAY, zero_vat_category=category))

    def test_foreign_currency_with_vat_in_euros(self):
        self.check(api.issue_invoice("usd", COMPANY, [api.Item("Service", 1, D("100.00"))], prices_include_tax=False,
                                     currency="USD", exchange_rate=D("1.08"), issue_date=DAY))

    def test_comments_deposits_credit_notes_and_part_payments(self):
        deposit = api.issue_invoice("d", COMPANY, [api.Item("Acompte 30 %", 1, D("360.00"))], deposit=True, issue_date=DAY)
        self.check(deposit)
        final = api.issue_invoice("fin", COMPANY, [api.Comment("Lot 1", title=True), api.Item("Tube", 2, D("500.00")),
                                                   api.Comment("Coupe à la demande")],
                                  prices_include_tax=False, deposits=[deposit], issue_date=DAY)
        self.check(final)
        api.record_payment("fin:p", final, D("100.00"), DAY)
        self.check(final)
        self.check(api.credit_invoice("fin:c", final, issue_date=DAY))
