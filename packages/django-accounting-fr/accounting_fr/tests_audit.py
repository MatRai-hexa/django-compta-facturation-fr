"""Corrections de l'audit : avoirs en double, création d'exercices, clôture, exercice clos en lecture seule."""
from datetime import date, timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from . import api, seal
from .models import Account, FiscalPeriod, LedgerEntry, SealChain, Transaction
from .posting import AccountingError, Line, close_period, post_entry, reverse_entry

TODAY = timezone.localdate()


def lines(amount="10.00"):
    return [Line(Account.objects.get(code="658000") if Account.objects.filter(code="658000").exists()
                 else Account.objects.create(code="658000", name="Charges"), debit=D(amount)),
            Line(Account.objects.get(code="401000"), credit=D(amount))]


def sale(key="v1", day=None):
    return api.post_sale(key, day or TODAY, "F1", "Vente", api.Party("C1", "Client"), [api.SaleLine(D("120.00"))],
                         validate=True, document=("invoice", "F1"))


class CreditNoteOnceTest(TestCase):
    def test_second_credit_note_is_refused(self):
        sale()
        first = api.post_credit_note("v1:avoir", "v1", TODAY, "AV1", "Avoir", validate=True)
        self.assertEqual(first.reversal_of.source_key, "v1")
        self.assertEqual(api.post_credit_note("v1:avoir", "v1", TODAY, "AV1", "Avoir").pk, first.pk)  # rejouée : idempotent
        with self.assertRaises(AccountingError):
            api.post_credit_note("v1:avoir-bis", "v1", TODAY, "AV1b", "Avoir bis", validate=True)
        self.assertEqual(Transaction.objects.filter(type="refund").count(), 1)

    def test_reversal_after_credit_note_is_refused(self):
        original = sale()
        api.post_credit_note("v1:avoir", "v1", TODAY, "AV1", "Avoir", validate=True)
        with self.assertRaises(AccountingError):
            reverse_entry(original)

    def test_credit_note_after_reversal_is_refused(self):
        original = sale()
        reverse_entry(original)
        with self.assertRaises(AccountingError):
            api.post_credit_note("v1:avoir", "v1", TODAY, "AV1", "Avoir", validate=True)


class PeriodCreationTest(TestCase):
    def setUp(self):
        api.AccountingSettings.get()

    def test_far_date_does_not_create_a_period(self):
        for day in (date(2062, 5, 1), date(2015, 3, 3)):
            with self.assertRaises(AccountingError):
                post_entry("OD", day, "Erreur de saisie", lines())
        self.assertEqual(FiscalPeriod.objects.count(), 0)

    def test_first_entry_creates_the_current_year(self):
        post_entry("OD", TODAY, "Première écriture", lines())
        self.assertEqual(FiscalPeriod.objects.get().name, str(TODAY.year))

    def test_next_year_follows_the_last_period_but_not_a_gap(self):
        post_entry("OD", TODAY, "A", lines())
        post_entry("OD", date(TODAY.year + 1, 2, 1), "B", lines())
        self.assertEqual(sorted(FiscalPeriod.objects.values_list("name", flat=True)),
                         [str(TODAY.year), str(TODAY.year + 1)])
        with self.assertRaises(AccountingError):
            post_entry("OD", date(TODAY.year + 3, 2, 1), "C", lines())


class ClosingTest(TestCase):
    def setUp(self):
        api.AccountingSettings.get()
        self.year = FiscalPeriod.objects.create(name="2030", date_start=date(2030, 1, 1), date_end=date(2030, 12, 31))

    def test_cannot_close_before_the_end_date(self):
        post_entry("OD", date(2030, 3, 1), "A", lines(), validate=True)
        with patch("accounting_fr.posting.closing_day", return_value=date(2030, 12, 30)):
            with self.assertRaisesMessage(AccountingError, "avant sa date de fin"):
                close_period(self.year)
        with patch("accounting_fr.posting.closing_day", return_value=date(2030, 12, 31)):
            self.assertTrue(close_period(self.year).is_closed)

    def test_previous_period_must_be_closed_first(self):
        previous = FiscalPeriod.objects.create(name="2029", date_start=date(2029, 1, 1), date_end=date(2029, 12, 31))
        with patch("accounting_fr.posting.closing_day", return_value=date(2031, 1, 5)):
            with self.assertRaisesMessage(AccountingError, "précédent"):
                close_period(self.year)
            close_period(previous)
            self.assertTrue(close_period(self.year).is_closed)

    def test_broken_chain_blocks_closing(self):
        txn = post_entry("OD", date(2030, 3, 1), "A", lines(), validate=True)
        Transaction.objects.filter(pk=txn.pk).update(description="falsifiée")  # modification directe en base
        with patch("accounting_fr.posting.closing_day", return_value=date(2031, 1, 5)):
            with self.assertRaisesMessage(AccountingError, "anomalies"):
                close_period(self.year)
        self.year.refresh_from_db()
        self.assertFalse(self.year.is_closed)

    def test_closed_period_is_read_only_in_admin(self):
        model_admin = admin.site._registry[FiscalPeriod]
        request = RequestFactory().get("/")
        open_fields = model_admin.get_readonly_fields(request, self.year)
        self.assertNotIn("date_end", open_fields)
        self.assertIn("closing_seal", open_fields)
        self.year.is_closed = True
        closed_fields = model_admin.get_readonly_fields(request, self.year)
        for name in ("name", "date_start", "date_end", "closing_index", "closing_seal"):
            self.assertIn(name, closed_fields)


class SealV2Test(TestCase):
    """L'empreinte couvre aussi la base HT de la TVA, les étiquettes et l'exercice."""

    def setUp(self):
        self.txn = sale("s1", date(2026, 3, 5))

    def test_vat_base_tampering_is_detected(self):
        self.assertTrue(seal.verify()["ok"])
        LedgerEntry.objects.filter(transaction=self.txn, vat_base__isnull=False).update(vat_base=D("1.00"))
        self.assertFalse(seal.verify()["ok"])

    def test_tags_tampering_is_detected(self):
        Transaction.objects.filter(pk=self.txn.pk).update(tags="territory:971")
        self.assertFalse(seal.verify()["ok"])

    def test_fiscal_period_tampering_is_detected(self):
        other = FiscalPeriod.objects.create(name="Autre", date_start=date(2030, 1, 1), date_end=date(2030, 12, 31))
        Transaction.objects.filter(pk=self.txn.pk).update(fiscal_period=other)
        self.assertFalse(seal.verify()["ok"])

    def test_legacy_v1_seal_is_still_accepted_and_counted(self):
        txn = Transaction.objects.select_related("journal").prefetch_related("entries__account").get(pk=self.txn.pk)
        legacy = seal.digest(seal.GENESIS, seal.payload(txn, version=1))
        Transaction.objects.filter(pk=txn.pk).update(seal=legacy)
        SealChain.objects.update(last_seal=legacy)
        result = seal.verify()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["legacy"], 1)


class CreditNoteOnReceiptsVatTest(TestCase):
    """Avoir sur une prestation dont la TVA est exigible à l'encaissement : 4457 pour la part encaissée, 4458 pour le reste."""

    def setUp(self):
        FiscalPeriod.objects.create(name="2026", date_start=date(2026, 1, 1), date_end=date(2026, 12, 31))
        self.party = api.Party("C1", "Client")
        api.post_sale("inv:1", date(2026, 3, 5), "F1", "Prestation", self.party,
                      [api.SaleLine(D("120.00"), D("0.2000"), kind="services")], validate=True, document=("invoice", "inv:1"))

    def pay(self, key, amount, refund=False):
        post = api.post_refund if refund else api.post_payment
        return post(key, date(2026, 4, 2), key, "Règlement", D(amount), "transfer", self.party,
                    document=("invoice", "inv:1"), validate=True)

    def balance(self, code):
        return Account.objects.get(code=code).get_balance()

    def test_unpaid_sale_credit_note_clears_pending_vat_only(self):
        api.post_credit_note("inv:1:avoir", "inv:1", date(2026, 4, 3), "AV1", "Avoir", validate=True)
        for code in ("445800", "445711", "411000"):
            self.assertEqual(self.balance(code), D("0.00"), code)

    def test_fully_paid_sale_credit_note_reverses_collected_vat(self):
        self.pay("inv:1:pay", "120.00")
        self.assertEqual(self.balance("445711"), D("-20.00"))
        api.post_credit_note("inv:1:avoir", "inv:1", date(2026, 4, 3), "AV1", "Avoir", validate=True)
        for code in ("445800", "445711"):
            self.assertEqual(self.balance(code), D("0.00"), code)
        self.assertEqual(self.balance("411000"), D("0.00") - D("120.00"))  # remboursement du client encore à faire

    def test_partially_paid_sale_splits_the_vat(self):
        self.pay("inv:1:pay", "60.00")  # 10 € de TVA devenus exigibles, 10 € en attente
        api.post_credit_note("inv:1:avoir", "inv:1", date(2026, 4, 3), "AV1", "Avoir", validate=True)
        self.assertEqual(self.balance("445711"), D("0.00"))
        self.assertEqual(self.balance("445800"), D("0.00"))

    def test_refund_after_credit_note_does_not_reverse_vat_twice(self):
        self.pay("inv:1:pay", "120.00")
        api.post_credit_note("inv:1:avoir", "inv:1", date(2026, 4, 3), "AV1", "Avoir", validate=True)
        self.pay("inv:1:refund", "120.00", refund=True)
        for code in ("445800", "445711", "411000"):
            self.assertEqual(self.balance(code), D("0.00"), code)


class Ca3DefaultTest(TestCase):
    def setUp(self):
        FiscalPeriod.objects.create(name="2026", date_start=date(2026, 1, 1), date_end=date(2026, 12, 31))
        api.post_sale("draft", date(2026, 3, 5), "F1", "Brouillon", api.Party("C1", "Client"), [api.SaleLine(D("120.00"))],
                      validate=False)
        from .tests import accountant
        self.client.force_login(accountant())

    def collected(self, query):
        response = self.client.get(reverse("accounting:vat_report") + query)
        return response.context["vat"]["collected"]

    def test_drafts_are_excluded_unless_the_form_is_submitted_without_the_box(self):
        self.assertEqual(self.collected(""), D("0.00"))
        self.assertEqual(self.collected("?start=2026-03-01&end=2026-03-31&validated_only=on"), D("0.00"))
        self.assertEqual(self.collected("?start=2026-03-01&end=2026-03-31"), D("20.00"))


class SettingsAuditTest(TestCase):
    def test_changes_are_logged_field_by_field(self):
        from types import SimpleNamespace

        from .admin import VATRateAdmin
        from .models import AuditLog, VATRate

        rate = VATRate.objects.get(rate=D("0.2000"))
        model_admin = VATRateAdmin(VATRate, admin.site)
        user = get_user_model().objects.create_superuser("root", "root@example.com", "x" * 12)
        request = RequestFactory().post("/")
        request.user = user
        rate.label = "TVA normale"
        form = SimpleNamespace(changed_data=["label"], initial={"label": "TVA 20 %"}, cleaned_data={"label": "TVA normale"})
        model_admin.save_model(request, rate, form, change=True)
        log = AuditLog.objects.get(action="settings_changed")
        self.assertEqual((log.user, log.model_name), (user, "VATRate"))
        self.assertIn("'TVA 20 %' → 'TVA normale'", log.details)
        pk = rate.pk
        model_admin.delete_model(request, rate)
        self.assertTrue(AuditLog.objects.filter(action="settings_deleted", object_id=pk).exists())
