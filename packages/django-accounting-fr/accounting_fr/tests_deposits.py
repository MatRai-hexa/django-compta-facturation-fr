"""Acomptes facturés (419100), déduction à la facture finale et ventes par territoire (0.4.0)."""
from datetime import date
from decimal import Decimal as D

from django.test import TestCase, override_settings

from . import api, reports
from .models import Account, AccountingSettings, FiscalPeriod

CUSTOMER = api.Party("C001", "Dupont SARL")


def balance(code):
    return Account.objects.get(code=code).get_balance()


@override_settings(ACCOUNTING={})
class DepositTest(TestCase):
    def setUp(self):
        FiscalPeriod.objects.create(name="2026", date_start=date(2026, 1, 1), date_end=date(2026, 12, 31))
        self.conf = AccountingSettings.get()

    def entries(self, txn):
        return {(e.account.code, e.debit, e.credit) for e in txn.entries.select_related("account")}

    def test_deposit_received_goods_vat_collected(self):
        # Biens : depuis 2023, la TVA de l'acompte est exigible à son encaissement
        txn = api.post_deposit("acompte:1", date(2026, 11, 2), "F2026-00001", "Acompte ARC-1", CUSTOMER,
                               [api.SaleLine(D("360.00"), D("0.20"))], received=True,
                               document=("ventes.acompte", 1))
        self.assertEqual(self.entries(txn), {("411000", D("360.00"), D("0")), ("419100", D("0"), D("300.00")),
                                             ("445711", D("0"), D("60.00"))})
        self.assertIn("acompte", txn.tags)

    def test_deposit_invoiced_before_payment_vat_pending_until_paid(self):
        txn = api.post_deposit("acompte:2", date(2026, 11, 2), "F2026-00002", "Acompte ARC-2", CUSTOMER,
                               [api.SaleLine(D("360.00"), D("0.20"))], document=("ventes.acompte", 2))
        self.assertIn(("445800", D("0"), D("60.00")), self.entries(txn))
        api.post_payment("acompte:2:paiement", date(2026, 11, 5), "VIR", "Acompte ARC-2", D("360.00"), "transfer",
                         CUSTOMER, document=("ventes.acompte", 2))
        self.assertEqual(balance("445800"), D("0.00"))
        self.assertEqual(balance("445711"), D("-60.00"))

    def test_services_on_debits_vat_collected_at_deposit_invoice(self):
        self.conf.vat_on_debits = True
        self.conf.save()
        txn = api.post_deposit("acompte:3", date(2026, 11, 2), "F3", "Acompte", CUSTOMER,
                               [api.SaleLine(D("120.00"), D("0.20"), kind="services")], document=("ventes.acompte", 3))
        self.assertIn(("445711", D("0"), D("20.00")), self.entries(txn))

    def test_final_invoice_clears_deposit(self):
        api.post_deposit("acompte:4", date(2026, 11, 2), "F4", "Acompte", CUSTOMER,
                         [api.SaleLine(D("360.00"), D("0.20"))], received=True, document=("ventes.acompte", 4))
        txn = api.post_sale("facture:F5", date(2026, 11, 30), "F5", "Facture F5", CUSTOMER,
                            [api.SaleLine(D("1000.00"), D("0.20")),
                             api.SaleLine(D("-300.00"), D("0.20"), account_code="419100")],
                            prices_include_tax=False)
        self.assertEqual(self.entries(txn), {("411000", D("840.00"), D("0")), ("419100", D("300.00"), D("0")),
                                             ("707000", D("0"), D("1000.00")), ("445711", D("0"), D("140.00"))})
        self.assertEqual(balance("419100"), D("0.00"))
        self.assertEqual(balance("445711"), D("-200.00"))
        ca3 = reports.ca3(date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual({r["code"]: r["base"] for r in ca3["operations"]}["01"], D("1000.00"))


@override_settings(ACCOUNTING={})
class TerritoryTest(TestCase):
    def setUp(self):
        FiscalPeriod.objects.create(name="2026", date_start=date(2026, 1, 1), date_end=date(2026, 12, 31))

    def test_accounts_and_ca3_lines(self):
        day = date(2026, 11, 10)
        api.post_sale("v:fr", day, "F1", "France", CUSTOMER, [api.SaleLine(D("100.00"), D("0.20"))],
                      prices_include_tax=False, territory="france")
        eu = api.post_sale("v:ue", day, "F2", "Allemagne", CUSTOMER, [api.SaleLine(D("400.00"), D("0"))],
                           prices_include_tax=False, territory="eu")
        api.post_sale("v:ue-s", day, "F3", "Belgique services", CUSTOMER,
                      [api.SaleLine(D("50.00"), D("0"), kind="services")], prices_include_tax=False, territory="eu")
        export = api.post_sale("v:exp", day, "F4", "Canada", CUSTOMER, [api.SaleLine(D("300.00"), D("0"))],
                               prices_include_tax=False, territory="export")
        api.post_sale("v:own", day, "F5", "Famille", CUSTOMER,
                      [api.SaleLine(D("20.00"), D("0"), account_code="707000")], prices_include_tax=False,
                      territory="export")
        api.post_sale("v:none", day, "F6", "Sans territoire", CUSTOMER, [api.SaleLine(D("10.00"), D("0"))],
                      prices_include_tax=False)
        self.assertIn("707200", {e.account.code for e in eu.entries.all()})
        self.assertIn("707300", {e.account.code for e in export.entries.all()})
        self.assertEqual(eu.tags, "territoire:eu")
        operations = {r["code"]: r["base"] for r in reports.ca3(day, day)["operations"]}
        self.assertEqual(operations, {"01": D("100.00"), "04": D("320.00"), "05": D("60.00"), "06": D("400.00")})

    def test_unknown_territory(self):
        with self.assertRaises(api.AccountingError):
            api.post_sale("v:x", date(2026, 11, 10), "F", "X", CUSTOMER, [api.SaleLine(D("1"), D("0"))], territory="mars")
