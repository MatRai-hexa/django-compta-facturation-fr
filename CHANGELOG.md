# Journal des versions

## 0.4.0

- django-facturation-fr : **factures en devise** (`currency`, code ISO 4217) ; une facture en devise qui
  porte de la TVA exige le cours (`exchange_rate`, 1 EUR = …) : la TVA est aussi indiquée en euros sur le
  PDF et dans le XML (BT-6 TaxCurrencyCode, BT-111). Les avoirs reprennent la devise et le cours.
- **PDF en français, anglais ou espagnol** (`language`) : libellés, mentions légales, dates et montants
  (1 234,56 € · $1,234.56 · 1.234,56 €) ; langue des métadonnées Factur-X.
- **Catégorie des lignes sans TVA** (`zero_vat_category`) : G export, K livraison intracommunautaire
  (pays et date de livraison, n° de TVA du client obligatoire), AE autoliquidation, O hors champ ; motif
  d'exonération et code VATEX (BT-121) dans le XML. Sans précision : exonération E, comme avant.
- Nature des opérations imprimée d'après les lignes de la facture.
- Pages de l'application : montants affichés dans la devise de la facture.
- Migration `0004_devise_langue` (champs ajoutés, valeurs par défaut : EUR, français).
- **Lignes de commentaire** (`api.Comment(text, title=False)`, mêlées aux `Item`) : titres de chapitre et textes
  sans montant, imprimés à leur place sur toute la largeur du tableau, hors des totaux, repris par l'avoir. La norme
  EN 16931 n'ayant pas de ligne sans montant (BG-25 : quantité, prix, montant et TVA obligatoires), le XML les porte
  en note de la ligne facturée qui les suit (BT-127, réunis par ligne) et, après la dernière ligne, en note
  d'en-tête (BT-22, sujet AAI). Champ `Invoice.comments`, `Invoice.lines_and_comments()`.
- **Factures d'acompte** (`issue_invoice(..., deposit=True)`) : type 386 dans le Factur-X et le e-reporting,
  titre « Facture d'acompte » (EN « Down payment invoice », ES « Factura de anticipo »), même numérotation que les
  factures. **Déduction sur la facture finale** (`deposits=[facture_acompte, ...]`) : une ligne négative par ligne
  de l'acompte (quantité −1, même taux, « Acompte déduit, facture … du … »), TVA de la facture finale sur la base
  nette, référence de chaque acompte (BG-3 / BT-25), mention « Acomptes déduits » ; refus si la déduction dépasse
  la base d'un taux, si l'acompte est déjà déduit ou annulé, ou en autre devise. `api.deposit_available()` : un
  acompte redevient déductible si la facture finale est annulée par un avoir.
- Migration `0005_commentaires_acomptes` (champs `comments`, `is_deposit`, `deducted_deposits`).
- django-accounting-fr : **compte de produit par ligne de vente** (`SaleLine(account_code="707100")`, par exemple
  par famille d'articles) ; vide : le compte des paramètres, comme avant. Le compte doit exister au plan comptable ;
  la TVA reste calculée par taux sur toute la facture et l'avoir reprend les comptes de la vente.
- **`api.post_deposit`** : facture d'acompte au journal VT, débit 411 TTC, crédit 419100 HT par taux et TVA.
  Exigibilité (CGI art. 269-2 ; acomptes sur livraisons de biens depuis le 1er janvier 2023, loi de finances pour
  2022 art. 30, BOI-TVA-BASE-20-10) : TVA collectée si l'acompte est encaissé (`received=True`) ou pour des
  prestations avec l'option pour les débits ; sinon en attente (4458) jusqu'à l'encaissement (`post_payment` avec le
  même `document`). Déduction à la facture finale : ligne négative sur 419100 dans `post_sale` (passée au débit).
- **Ventes par territoire** : `post_sale(territory="france" | "eu" | "export")`, noté sur l'écriture
  (`territoire:…`). Comptes « Ventes dans l'UE » (707200) et « Ventes à l'export » (707300) des paramètres pour les
  lignes sans compte propre (le compte d'une famille reste prioritaire). Aide à la CA3 : ventes sans TVA en ligne 04
  (exportations, case E1), 06 (livraisons intracommunautaires de biens, F2) et 05 (autres, dont prestations de
  services intracommunautaires, E2) au lieu d'une ligne 05 « à ventiler ».
- Migration `0016_territoires_acomptes` : paramètres `deposit_account`, `eu_sales_account`, `export_sales_account`,
  renseignés (419100, 707200, 707300, créés au besoin) sur une comptabilité existante.
- **TVA 8,5 % (DOM)** au plan comptable par défaut : compte 445715 « TVA collectée 8,5 % (DOM) » et taux 0,0850,
  ligne 10 de l'aide à la CA3. Une comptabilité existante l'obtient en relançant `install_chart` (seuls les comptes et
  taux absents sont créés) ; migration `0017_vat_dom_8_5` : ajoutés à une comptabilité existante. Message d'un taux non paramétré : indique où l'ajouter (administration › Taux de TVA).

## 0.3.0

- E-reporting 10.1 : les factures aux professionnels établis hors de France transmettent leurs remises (TG-20)
  et leurs lignes (TG-24 : quantité et unité, prix unitaire net HT, désignation), obligatoires à partir du 01/09/2027.
- README : chemins des modules mis à jour (`accounting_fr`, `facturation_fr`).

## 0.2.0

- Modules renommés `accounting_fr` et `facturation_fr` (au lieu de `accounting` et `invoicing`, déjà pris par d'autres
  paquets sur PyPI) ; les libellés d'application restent `accounting` et `invoicing` : tables, migrations, droits et
  espaces d'URL inchangés, aucune migration à rejouer. Mettre à jour `INSTALLED_APPS`, `include()` et les imports.
- Première publication sur PyPI.

## 0.1.0

- Première version publique.
