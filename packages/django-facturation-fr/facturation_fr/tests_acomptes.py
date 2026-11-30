"""Lignes de commentaire, factures d'acompte et leur déduction de la facture finale (0.4.0)."""
from datetime import date
from decimal import Decimal as D

from django.test import TestCase, override_settings

from . import api
from .amounts import Item
from .tests import COMPANY, MEDIA, NS, configure_seller, pdf_text, xml_of


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class CommentLinesTest(TestCase):
    def setUp(self):
        configure_seller()

    def test_comments_keep_their_place_outside_totals(self):
        invoice = api.issue_invoice("c:1", COMPANY, [
            api.Comment("Lot 1 - Châssis", title=True),
            Item("Tube 40x40", 2, D("50.00")),
            api.Comment("Coupe à la demande"),
            Item("Platine", 1, D("100.00")),
            api.Comment("Livraison sur chantier"),
        ], prices_include_tax=False, issue_date=date(2026, 11, 30))
        self.assertEqual(invoice.total_ht, D("200.00"))
        self.assertEqual(invoice.lines.count(), 2)
        order = [(kind, item["text"] if kind == "comment" else item.description)
                 for kind, item in invoice.lines_and_comments()]
        self.assertEqual(order, [("comment", "Lot 1 - Châssis"), ("line", "Tube 40x40"),
                                 ("comment", "Coupe à la demande"), ("line", "Platine"),
                                 ("comment", "Livraison sur chantier")])
        root = xml_of(invoice)  # XML validé par le schéma Factur-X EN 16931
        lines = root.findall(".//ram:IncludedSupplyChainTradeLineItem", NS)
        self.assertEqual(len(lines), 2)  # pas de ligne sans montant dans le XML
        notes = [l.findtext("ram:AssociatedDocumentLineDocument/ram:IncludedNote/ram:Content", namespaces=NS)
                 for l in lines]
        self.assertEqual(notes, ["Lot 1 - Châssis", "Coupe à la demande"])
        header = [n.findtext("ram:Content", namespaces=NS) for n in
                  root.findall("rsm:ExchangedDocument/ram:IncludedNote", NS)]
        self.assertIn("Livraison sur chantier", header)
        content = pdf_text(invoice)
        self.assertLess(content.index("Lot 1 - Châssis"), content.index("Tube 40x40"))
        self.assertLess(content.index("Platine"), content.index("Livraison sur chantier"))

    def test_credit_note_keeps_comments(self):
        invoice = api.issue_invoice("c:2", COMPANY, [api.Comment("Chapitre A", title=True), Item("Vis", 10, D("1.00"))],
                                    prices_include_tax=False)
        credit = api.credit_invoice("c:2:avoir", invoice)
        self.assertEqual(credit.comments, invoice.comments)

    def test_comments_alone_are_not_an_invoice(self):
        with self.assertRaises(api.InvoicingError):
            api.issue_invoice("c:3", COMPANY, [api.Comment("Rien à facturer")])


@override_settings(MEDIA_ROOT=MEDIA, INVOICING={})
class DepositInvoiceTest(TestCase):
    def setUp(self):
        configure_seller()

    def deposit(self, key="a:1", ttc="360.00"):
        return api.issue_invoice(key, COMPANY, [Item("Acompte 30 % sur commande ARC-0042", 1, D(ttc))],
                                 prices_include_tax=True, deposit=True, issue_date=date(2026, 11, 2),
                                 paid_at=date(2026, 11, 2), payment_method="Virement")

    def test_deposit_invoice_type_386(self):
        deposit = self.deposit()
        self.assertTrue(deposit.is_deposit)
        self.assertEqual((deposit.total_ht, deposit.total_vat, deposit.total_ttc), (D("300.00"), D("60.00"), D("360.00")))
        self.assertEqual(xml_of(deposit).findtext(".//rsm:ExchangedDocument/ram:TypeCode", namespaces=NS), "386")
        self.assertIn("Facture d'acompte\nF2026-00001", pdf_text(deposit))
        self.assertTrue(api.deposit_available(deposit))

    def test_final_invoice_deducts_deposit(self):
        deposit = self.deposit()
        final = api.issue_invoice("f:1", COMPANY, [Item("Châssis soudé", 1, D("1000.00"))], prices_include_tax=False,
                                  deposits=[deposit], issue_date=date(2026, 11, 30))
        self.assertEqual((final.total_ht, final.total_vat, final.total_ttc), (D("700.00"), D("140.00"), D("840.00")))
        deduction = final.lines.get(position=2)
        self.assertEqual((deduction.quantity, deduction.net_amount, deduction.vat_rate),
                         (D("-1"), D("-300.00"), D("0.2000")))
        self.assertIn("F2026-00001", deduction.description)
        self.assertEqual(deposit.total_vat + final.total_vat, D("200.00"))  # TVA de la vente, comptée une fois
        root = xml_of(final)
        self.assertEqual(root.findtext(".//rsm:ExchangedDocument/ram:TypeCode", namespaces=NS), "380")
        self.assertEqual(root.findtext(".//ram:InvoiceReferencedDocument/ram:IssuerAssignedID", namespaces=NS),
                         deposit.number)
        self.assertIn("Acomptes déduits", pdf_text(final))
        self.assertFalse(api.deposit_available(deposit))
        with self.assertRaises(api.InvoicingError):  # déjà déduit
            api.issue_invoice("f:2", COMPANY, [Item("Autre", 1, D("1000.00"))], prices_include_tax=False,
                              deposits=[deposit])
        # facture finale annulée : l'acompte redevient déductible
        api.credit_invoice("f:1:avoir", final)
        self.assertTrue(api.deposit_available(deposit))

    def test_deduction_cannot_exceed_invoice(self):
        deposit = self.deposit()
        with self.assertRaises(api.InvoicingError):
            api.issue_invoice("f:3", COMPANY, [Item("Petite pièce", 1, D("100.00"))], prices_include_tax=False,
                              deposits=[deposit])
