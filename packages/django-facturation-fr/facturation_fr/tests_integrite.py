"""Corrections de l'audit : avoir unique, numérotation chronologique, factures émises inaltérables."""
from datetime import date
from decimal import Decimal as D
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from . import api
from .management.commands.verifier_factures import verify
from .models import Invoice, InvoiceLine
from .tests import CUSTOMER, MEDIA, configure_seller  # noqa: F401  (MEDIA : dossier temporaire des PDF)
from django.test import override_settings


@override_settings(MEDIA_ROOT=MEDIA)
class IntegrityTest(TestCase):
    def setUp(self):
        configure_seller()

    def issue(self, key, day, price="10.00"):
        return api.issue_invoice(key, CUSTOMER, [api.Item("A", 1, D(price))], issue_date=day)

    def test_one_credit_note_per_invoice(self):
        invoice = self.issue("a", date(2026, 3, 1))
        credit = api.credit_invoice("a:avoir", invoice, issue_date=date(2026, 3, 2))
        self.assertEqual(api.credit_invoice("a:avoir", invoice).pk, credit.pk)  # même clé : idempotent
        with self.assertRaises(api.InvoicingError):
            api.credit_invoice("a:avoir-2", invoice, issue_date=date(2026, 3, 3))
        self.assertEqual(invoice.credit_notes.count(), 1)

    def test_numbering_is_chronological(self):
        self.issue("a", date(2026, 3, 10))
        with self.assertRaisesMessage(api.InvoicingError, "chronologique"):
            self.issue("b", date(2026, 3, 9))
        self.assertEqual(self.issue("c", date(2026, 3, 10)).number, "F2026-00002")  # même jour : accepté
        self.assertEqual(Invoice.objects.count(), 2)  # le refus ne consomme pas de numéro
        self.assertEqual(self.issue("d", date(2026, 4, 1)).number, "F2026-00003")
        self.assertEqual(self.issue("e", date(2025, 12, 31)).number, "F2025-00001")  # autre année, autre série

    def test_issued_invoice_cannot_be_deleted_even_in_bulk(self):
        invoice = self.issue("a", date(2026, 3, 1))
        for attempt in (invoice.delete, Invoice.objects.filter(pk=invoice.pk).delete,
                        InvoiceLine.objects.filter(invoice=invoice).delete, invoice.lines.first().delete):
            with self.assertRaises(ValidationError), transaction.atomic():
                attempt()
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())
        self.assertEqual(invoice.lines.count(), 1)

    def test_admin_is_read_only(self):
        invoice = self.issue("a", date(2026, 3, 1))
        admin_user = get_user_model().objects.create_superuser("root", "r@x.fr", "x" * 12)
        self.client.force_login(admin_user)
        url = reverse("admin:invoicing_invoice_change", args=[invoice.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertNotContains(self.client.get(url), 'name="_save"')
        self.assertEqual(self.client.post(url, {"_save": "1"}).status_code, 403)

    def test_verify_command(self):
        first = self.issue("a", date(2026, 3, 1))
        self.issue("b", date(2026, 3, 2))
        out = StringIO()
        call_command("verifier_factures", stdout=out)
        self.assertIn("2 facture(s) conforme(s)", out.getvalue())
        with first.pdf.open("wb") as handle:  # PDF remplacé après l'émission
            handle.write(b"%PDF-1.4 falsifie")
        self.assertTrue(any("PDF modifié" in e for e in verify()))
        with self.assertRaises(CommandError):
            call_command("verifier_factures", stdout=StringIO())

    def test_verify_detects_numbering_and_date_anomalies(self):
        self.issue("a", date(2026, 3, 1))
        second = self.issue("b", date(2026, 3, 2))
        Invoice.objects.filter(pk=second.pk).update(issue_date=date(2026, 2, 1))  # contournement direct en base
        self.assertTrue(any("avant la facture précédente" in e for e in verify()))
        self.issue("c", date(2026, 3, 5))
        Invoice.objects.filter(number="F2026-00002").update(number="F2026-00007")
        self.assertTrue(any("discontinue" in e for e in verify()))


@override_settings(MEDIA_ROOT=MEDIA)
class ValidationAtIssueTest(TestCase):
    """Contrôles à l'émission : taux de TVA, exonération, échéance, total négatif, mentions du vendeur."""

    PRO = api.Buyer("Martin SARL", "5 avenue Foch", "75016", "Paris", siren="732829320", vat_number="FR40732829320")
    DAY = date(2026, 3, 10)

    def setUp(self):
        configure_seller()

    def issue(self, key="k", buyer=CUSTOMER, items=None, **kwargs):
        return api.issue_invoice(key, buyer, items or [api.Item("A", 1, D("10.00"))], issue_date=self.DAY, **kwargs)

    def test_unknown_vat_rate_is_refused(self):
        with self.assertRaisesMessage(api.InvoicingError, "Taux de TVA inconnu"):
            self.issue(items=[api.Item("A", 1, D("10.00"), D("0.19"))])
        with self.assertRaisesMessage(api.InvoicingError, "Taux de TVA inconnu"):
            self.issue(items=[api.Item("A", 1, D("10.00"))], allowances=[api.Allowance("Remise", D("1.00"), D("0.07"))])
        self.assertEqual(Invoice.objects.count(), 0)

    def test_french_rates_are_accepted_and_the_list_is_configurable(self):
        for i, rate in enumerate(("0.20", "0.10", "0.055", "0.021", "0.085")):
            self.issue(f"r{i}", items=[api.Item("A", 1, D("10.00"), D(rate))])
        with override_settings(INVOICING={"VAT_RATES": ["0.20"]}):
            with self.assertRaises(api.InvoicingError):
                self.issue("x", items=[api.Item("A", 1, D("10.00"), D("0.10"))])

    def test_zero_vat_needs_an_exemption_mention(self):
        zero = [api.Item("A", 1, D("10.00"), D("0"))]
        with self.assertRaisesMessage(api.InvoicingError, "motif d'exonération"):
            self.issue("z", items=zero)
        self.assertEqual(self.issue("z1", items=zero, vat_exemption="TVA non applicable, art. 293 B du CGI").vat_exemption[:3], "TVA")
        configure_seller(vat_exemption="TVA non applicable, art. 293 B du CGI")  # ou mention par défaut des paramètres
        self.issue("z2", items=zero)

    def test_credit_note_of_zero_vat_invoice_is_not_blocked(self):
        configure_seller(vat_exemption="TVA non applicable, art. 293 B du CGI")
        invoice = self.issue("z", items=[api.Item("A", 1, D("10.00"), D("0"))])
        configure_seller(vat_exemption="")
        self.assertEqual(api.credit_invoice("z:avoir", invoice, issue_date=self.DAY).kind, Invoice.Kind.CREDIT_NOTE)

    def test_due_date_cannot_precede_issue_date(self):
        with self.assertRaisesMessage(api.InvoicingError, "précède"):
            self.issue(due_date=date(2026, 3, 9))

    def test_professional_payment_term_is_capped(self):
        with self.assertRaisesMessage(api.InvoicingError, "L441-10"):
            self.issue("a", self.PRO, due_date=date(2026, 5, 20))  # 71 jours
        self.issue("b", self.PRO, due_date=date(2026, 5, 9))       # 60 jours
        self.issue("c", self.PRO, due_date=date(2026, 4, 30))      # 45 jours fin de mois : 24 avril -> fin avril
        self.issue("d", self.PRO, due_date=date(2026, 4, 24))

    def test_end_of_month_term_is_accepted(self):
        invoice = api.issue_invoice("e", self.PRO, [api.Item("A", 1, D("10.00"))], issue_date=date(2026, 3, 28),
                                    due_date=date(2026, 5, 31))  # 28/03 + 45 j = 12/05 -> fin de mois 31/05
        self.assertEqual(invoice.due_date, date(2026, 5, 31))
        with self.assertRaises(api.InvoicingError):
            api.issue_invoice("f", self.PRO, [api.Item("A", 1, D("10.00"))], issue_date=date(2026, 3, 29),
                              due_date=date(2026, 6, 15))

    def test_consumer_is_not_subject_to_the_professional_cap(self):
        self.issue("c", due_date=date(2026, 9, 1))

    def test_negative_invoice_is_refused(self):
        with self.assertRaisesMessage(api.InvoicingError, "avoir"):
            self.issue(items=[api.Item("A", 1, D("-10.00"))])

    def test_seller_legal_form_is_required(self):
        configure_seller(seller_legal_form="")
        with self.assertRaisesMessage(api.InvoicingError, "forme juridique"):
            self.issue()

    def test_company_needs_capital_and_rcs_but_sole_trader_does_not(self):
        configure_seller(seller_capital="")
        with self.assertRaisesMessage(api.InvoicingError, "capital social"):
            self.issue("a")
        configure_seller(seller_capital="10 000 €", seller_rcs="")
        with self.assertRaisesMessage(api.InvoicingError, "RCS"):
            self.issue("b")
        configure_seller(seller_legal_form="EI", seller_capital="", seller_rcs="")
        self.assertTrue(self.issue("c").number)


class SandboxGateTest(TestCase):
    def test_sandbox_is_offered_only_in_debug_or_when_allowed(self):
        from .platforms import registry

        with override_settings(INVOICING={}, DEBUG=False):
            self.assertNotIn("sandbox", registry())
            self.assertIn("manual", registry())
        with override_settings(INVOICING={}, DEBUG=True):
            self.assertIn("sandbox", registry())
        with override_settings(INVOICING={"ALLOW_SANDBOX": True}, DEBUG=False):
            self.assertIn("sandbox", registry())
