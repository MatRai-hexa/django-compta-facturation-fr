"""Règlements partiels : enregistrement, documents, statut 212, e-reporting, relevé, migration."""
from datetime import date
from decimal import Decimal as D
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from lxml import etree

from . import api, einvoicing, ereporting
from .cii import build_cii
from .management.commands.verifier_factures import verify
from .models import EReport, Invoice, InvoicePayment, InvoicingSettings, Transmission
from .platforms import sandbox
from .tests import COMPANY, CUSTOMER, MEDIA, configure_seller
from .tests_einvoicing import GERMAN, configure_ereporting, use_platform, xml_of

DAY = date(2026, 9, 12)
NS = {"ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"}


def amounts(invoice):
    root = etree.fromstring(build_cii(Invoice.objects.get(pk=invoice.pk), InvoicingSettings.get()))
    return {tag: root.findtext(f".//ram:{tag}", namespaces=NS) for tag in ("TotalPrepaidAmount", "DuePayableAmount", "GrandTotalAmount")}


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"ALLOW_SANDBOX": True})
class RecordPaymentTest(TestCase):
    def setUp(self):
        configure_seller()
        self.invoice = api.issue_invoice("a", COMPANY, [api.Item("Prestation", 1, D("100.00"), nature="services")],
                                         prices_include_tax=False, issue_date=DAY)  # 120 € TTC

    def test_two_payments_settle_the_invoice(self):
        api.record_payment("a:p1", self.invoice, D("50.00"), date(2026, 9, 20), method="Virement", reference="VIR-1")
        self.assertEqual((self.invoice.paid_amount, self.invoice.balance_due, self.invoice.is_paid), (D("50.00"), D("70.00"), False))
        self.assertIsNone(self.invoice.settled_at)
        api.record_payment("a:p2", self.invoice, D("70.00"), date(2026, 10, 3), method="Chèque")
        self.assertEqual((self.invoice.balance_due, self.invoice.is_paid, self.invoice.settled_at), (D("0.00"), True, date(2026, 10, 3)))
        self.assertEqual(self.invoice.last_payment_method, "Chèque")

    def test_idempotent_by_key_and_bounded(self):
        first = api.record_payment("a:p1", self.invoice, D("50.00"), DAY)
        self.assertEqual(api.record_payment("a:p1", self.invoice, D("50.00"), DAY).pk, first.pk)
        self.assertEqual(self.invoice.payments.count(), 1)
        with self.assertRaisesMessage(api.InvoicingError, "refusé"):
            api.record_payment("a:p2", self.invoice, D("70.01"), DAY)  # dépasse le solde
        with self.assertRaises(api.InvoicingError):
            api.record_payment("a:p3", self.invoice, D("0"), DAY)
        with self.assertRaisesMessage(api.InvoicingError, "refusé"):
            api.record_payment("a:p4", self.invoice, D("-60.00"), DAY)  # plus que reçu

    def test_negative_payment_reverses_a_payment(self):
        api.record_payment("a:p1", self.invoice, D("120.00"), DAY)
        api.record_payment("a:p1:cancel", self.invoice, D("-120.00"), DAY)
        self.assertEqual((self.invoice.paid_amount, self.invoice.is_paid), (D("0.00"), False))

    def test_payments_are_immutable(self):
        payment = api.record_payment("a:p1", self.invoice, D("10.00"), DAY)
        payment.amount = D("99.00")
        with self.assertRaises(ValidationError):
            payment.save()
        with self.assertRaises(ValidationError):
            payment.delete()
        with self.assertRaises(ValidationError), transaction.atomic():
            InvoicePayment.objects.filter(pk=payment.pk).delete()
        self.assertEqual(InvoicePayment.objects.get(pk=payment.pk).amount, D("10.00"))

    def test_issue_already_paid_creates_the_single_payment(self):
        invoice = api.issue_invoice("b", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False,
                                    issue_date=DAY, paid_at=DAY, payment_method="Carte")
        self.assertEqual([(p.amount, p.date, p.method) for p in invoice.payments.all()], [(D("120.00"), DAY, "Carte")])
        self.assertTrue(invoice.is_paid)
        with self.assertRaises(api.InvoicingError):
            api.record_payment("b:more", invoice, D("1.00"), DAY)

    def test_on_payment_hook_is_called(self):
        calls = []
        import facturation_fr.tests_reglements as module
        module.HOOK_CALLS = calls
        with override_settings(INVOICING={"ON_PAYMENT": ["facturation_fr.tests_reglements.hook"]}):
            with self.captureOnCommitCallbacks(execute=True):
                api.record_payment("a:p1", self.invoice, D("10.00"), DAY)
        self.assertEqual(calls, [D("10.00")])

    def test_verifier_factures_flags_overpayment(self):
        api.record_payment("a:p1", self.invoice, D("120.00"), DAY)
        self.assertEqual(verify(), [])
        InvoicePayment.objects.create(invoice=self.invoice, key="rogue", date=DAY, amount=D("5.00"))  # contourne l'API
        self.assertTrue(any("règlements" in e for e in verify()))


HOOK_CALLS = []


def hook(payment):
    HOOK_CALLS.append(payment.amount)


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"ALLOW_SANDBOX": True})
class DocumentsTest(TestCase):
    def setUp(self):
        configure_seller()

    def test_xml_amounts_follow_the_payments_at_issue(self):
        unpaid = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)
        self.assertEqual(amounts(unpaid), {"TotalPrepaidAmount": None, "DuePayableAmount": "120.00", "GrandTotalAmount": "120.00"})
        paid = api.issue_invoice("p", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY, paid_at=DAY)
        self.assertEqual(amounts(paid), {"TotalPrepaidAmount": "120.00", "DuePayableAmount": "0.00", "GrandTotalAmount": "120.00"})

    def test_xml_rebuilt_after_a_partial_payment_is_consistent(self):
        invoice = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)
        api.record_payment("u:p1", invoice, D("45.00"), DAY)
        self.assertEqual(amounts(invoice), {"TotalPrepaidAmount": "45.00", "DuePayableAmount": "75.00", "GrandTotalAmount": "120.00"})

    def test_issued_pdf_is_not_touched_by_payments(self):
        invoice = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)
        before = invoice.pdf_sha256
        api.record_payment("u:p1", invoice, D("45.00"), DAY)
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).pdf_sha256, before)
        self.assertEqual(verify(), [])

    def test_statement_pdf(self):
        from .document import render_statement

        invoice = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)
        api.record_payment("u:p1", invoice, D("45.00"), DAY, method="Virement")
        pdf = render_statement(invoice, today=date(2026, 10, 1))
        self.assertTrue(pdf.startswith(b"%PDF"))
        from pypdf import PdfReader
        text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
        self.assertIn("45,00", text)
        self.assertIn("75,00", text)


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"ALLOW_SANDBOX": True})
class LifecycleTest(TestCase):
    def setUp(self):
        configure_seller()
        sandbox.SENT_STATUSES.clear()
        use_platform("sandbox")

    def test_one_status_212_per_payment(self):
        invoice = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)
        einvoicing.sync()
        transmission = Transmission.objects.get(invoice=invoice)
        api.record_payment("u:p1", invoice, D("20.00"), date(2026, 9, 20))
        einvoicing.sync()
        transmission.refresh_from_db()
        self.assertTrue(transmission.payment_reported)
        api.record_payment("u:p2", invoice, D("100.00"), date(2026, 9, 25))
        transmission.refresh_from_db()
        self.assertFalse(transmission.payment_reported)  # un nouveau règlement reste à transmettre
        einvoicing.sync()
        cashed = [s for s in sandbox.SENT_STATUSES if s[0] == "212"]
        self.assertEqual([(s[2], s[3]) for s in cashed], [("20.00", "2026-09-20"), ("100.00", "2026-09-25")])
        self.assertEqual(list(transmission.events.filter(code=212).values_list("message", flat=True)),
                         ["20.00 € encaissés le 20/09/2026, reste 100.00 €", "100.00 € encaissés le 25/09/2026, facture soldée"])
        einvoicing.sync()
        self.assertEqual(len([s for s in sandbox.SENT_STATUSES if s[0] == "212"]), 2)  # rien n'est retransmis


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"ALLOW_SANDBOX": True})
class EReportingTest(TestCase):
    def setUp(self):
        configure_seller()
        configure_ereporting()

    def report(self):
        return einvoicing.build_ereport(date(2026, 9, 1), date(2026, 9, 30), kind=EReport.PAYMENTS)

    def test_b2c_partial_payments_are_prorated_over_rates(self):
        # 24 € TTC de biens (hors périmètre des encaissements) + 60 € à 20 % + 21 € à 5,5 % de services : 105 € TTC
        invoice = api.issue_invoice("m", CUSTOMER, [api.Item("T-shirt", 1, D("24.00")),
                                                    api.Item("Atelier", 1, D("60.00"), nature="services"),
                                                    api.Item("Livret", 1, D("21.00"), D("0.055"), nature="services")], issue_date=DAY)
        self.assertEqual(invoice.total_ttc, D("105.00"))
        api.record_payment("m:1", invoice, D("52.50"), date(2026, 9, 14))
        api.record_payment("m:2", invoice, D("52.50"), date(2026, 9, 28))
        rows = [(r["flow"], r["date"], r["rate"], r["amount"]) for r in self.report().rows]
        self.assertEqual(rows, [("10.4", "2026-09-14", "0.0550", "10.50"), ("10.4", "2026-09-14", "0.2000", "30.00"),
                                ("10.4", "2026-09-28", "0.0550", "10.50"), ("10.4", "2026-09-28", "0.2000", "30.00")])

    def test_prorated_total_is_exact_to_the_cent(self):
        invoice = api.issue_invoice("m", CUSTOMER, [api.Item("A", 1, D("33.33"), nature="services"),
                                                    api.Item("B", 1, D("33.34"), D("0.10"), nature="services")], issue_date=DAY)
        for i, amount in enumerate(("10.01", "20.02", "36.64")):  # 66,67 €
            api.record_payment(f"m:{i}", invoice, D(amount), date(2026, 9, 14 + i))
        self.assertEqual(sum(D(r["amount"]) for r in self.report().rows), invoice.total_ttc)

    def test_foreign_b2b_one_payment_block_per_date(self):
        invoice = api.issue_invoice("de", GERMAN, [api.Item("Audit", 1, D("500.00"), D("0"), nature="services")],
                                    prices_include_tax=False, issue_date=DAY, vat_exemption="Exonération")
        api.record_payment("de:1", invoice, D("200.00"), date(2026, 9, 15))
        api.record_payment("de:2", invoice, D("300.00"), date(2026, 9, 22))
        report = self.report()
        self.assertEqual([(r["flow"], r["invoice"], r["date"], r["amount"]) for r in report.rows],
                         [("10.2", invoice.number, "2026-09-15", "200.00"), ("10.2", invoice.number, "2026-09-22", "300.00")])
        self.assertEqual(report.error, "")
        payments = xml_of(report).findall("PaymentsReport/Invoice/Payment")
        self.assertEqual([(p.findtext("Date"), p.findtext("SubTotals/Amount")) for p in payments],
                         [("20260915", "200.00"), ("20260922", "300.00")])

    def test_payments_outside_the_period_and_refunds(self):
        invoice = api.issue_invoice("m", CUSTOMER, [api.Item("Atelier", 1, D("60.00"), nature="services")], issue_date=DAY)
        api.record_payment("m:1", invoice, D("60.00"), date(2026, 9, 14))
        api.record_payment("m:cancel", invoice, D("-60.00"), date(2026, 10, 2))
        self.assertEqual([r["amount"] for r in self.report().rows], ["60.00"])
        octo = einvoicing.build_ereport(date(2026, 10, 1), date(2026, 10, 31), kind=EReport.PAYMENTS)
        self.assertEqual([r["amount"] for r in octo.rows], ["-60.00"])


class MigrationTest(TestCase):
    def test_paid_invoices_become_single_payments(self):
        from importlib import import_module

        from django.apps import apps

        migration = import_module("facturation_fr.migrations.0006_reglements")
        configure_seller()
        with override_settings(MEDIA_ROOT=MEDIA):
            invoice = api.issue_invoice("old", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False,
                                        issue_date=DAY, paid_at=date(2026, 9, 14), payment_method="Virement")
            Transmission.objects.create(invoice=invoice, platform="manual", payment_reported=True)
        InvoicePayment.objects.all()._raw_delete(using="default")  # état d'avant la migration
        migration.payments_from_paid_at(apps, None)
        payment = InvoicePayment.objects.get(invoice=invoice)
        self.assertEqual((payment.amount, payment.date, payment.method, payment.reported),
                         (D("120.00"), date(2026, 9, 14), "Virement", True))
        self.assertTrue(Invoice.objects.get(pk=invoice.pk).is_paid)


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={"ALLOW_SANDBOX": True})
class PagesTest(TestCase):
    def setUp(self):
        configure_seller()
        self.invoice = api.issue_invoice("u", COMPANY, [api.Item("A", 1, D("100.00"))], prices_include_tax=False, issue_date=DAY)

    def login(self, *codenames):
        name = f"u{get_user_model().objects.count()}@example.com"
        user = get_user_model().objects.create_user(name, name, "x" * 12)
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
        self.client.force_login(user)

    def test_form_records_a_payment_once(self):
        self.login("view_invoice", "add_invoicepayment")
        url = reverse("invoicing:payment", args=[self.invoice.pk])
        data = {"amount": "50,00", "date": "2026-09-20", "method": "Virement", "token": "t1"}
        self.client.post(url, data)
        self.client.post(url, data)  # double envoi du même formulaire
        self.assertEqual(self.invoice.payments.count(), 1)
        page = self.client.get(reverse("invoicing:detail", args=[self.invoice.pk]))
        self.assertContains(page, "sur 120,00")
        self.assertEqual(self.client.get(reverse("invoicing:statement", args=[self.invoice.pk])).status_code, 200)

    def test_form_needs_the_permission_and_refuses_overpayment(self):
        self.login("view_invoice")
        url = reverse("invoicing:payment", args=[self.invoice.pk])
        self.assertEqual(self.client.post(url, {"amount": "10"}).status_code, 403)
        self.login("add_invoicepayment")
        self.client.post(url, {"amount": "999", "token": "x"})
        self.assertEqual(self.invoice.payments.count(), 0)
