# Journal des versions

## Non publié — corrections de l'audit (points 1 à 7 et suites)

Audit du 04/12/2026 ; chaque défaut a été reproduit avant correction et est couvert par un test
(`accounting_fr/tests_audit.py`, `facturation_fr/tests_integrite.py`).

- **1. Un seul avoir par facture.** `credit_invoice` refuse une facture déjà créditée (même avec une autre clé),
  sous verrou ; rejouer la même clé renvoie toujours l'avoir existant. Côté comptabilité, `post_credit_note` lie
  l'avoir à la vente (`reversal_of`) et refuse un second avoir ; `reverse_entry` refuse d'annuler une écriture déjà
  annulée par un avoir, et inversement.
- **2. Numérotation chronologique.** Une facture ne peut plus être datée avant la dernière facture de sa série
  (préfixe et année) : `InvoicingError`, sans consommer de numéro. Même jour accepté ; autre année = autre série.
- **3. Factures émises inaltérables.** Suppression bloquée aussi par `QuerySet.delete()` et les cascades (signaux
  `pre_delete` sur `Invoice` et `InvoiceLine`, comme pour les écritures) ; l'administration devient une consultation
  seule (plus d'erreur 500 à l'enregistrement). Nouvelle commande `python manage.py verifier_factures` : PDF conforme
  à son empreinte SHA-256, numérotation continue et chronologique (code de sortie 1 en cas d'anomalie).
- **4. Exercices.** L'exercice civil n'est créé automatiquement que s'il prolonge sans trou le dernier exercice (ou,
  à la toute première écriture, s'il est dans l'année du jour ±1) : une date erronée comme 2062 est refusée.
  `close_period` refuse : une clôture avant la date de fin, un exercice précédent non clôturé, une chaîne
  d'empreintes en anomalie. Un exercice clôturé est en lecture seule dans l'administration (dates, nom, sceau).
- Tests existants adaptés (clôtures simulées après la fin d'exercice, factures datées dans l'ordre).

- django-accounting-fr : **sceau v2** — l'empreinte couvre aussi l'exercice, les étiquettes (`tags`) et la base HT de
  chaque ligne de TVA (`vat_base`, base de la CA3). Les écritures déjà scellées (v1) restent vérifiables et sont
  comptées dans `verify()["legacy"]` : leurs nouveaux champs ne sont protégés qu'à partir de la prochaine validation.
- **Avoir sur prestation à TVA à l'encaissement** : la TVA déjà devenue exigible est reprise sur 4457x, seule la part
  encore en attente l'est sur 4458 (au prorata si l'encaissement est partiel) ; plus d'écriture déséquilibrée en CA3.
- django-facturation-fr : **contrôles à l'émission** — taux de TVA parmi les taux français (réglage
  `INVOICING["VAT_RATES"]`) ; motif d'exonération obligatoire dès qu'une ligne est à 0 % ; échéance jamais avant
  l'émission et, pour un client professionnel, au plus 60 jours (ou 45 jours fin de mois, art. L441-10) ; facture à
  total négatif refusée (émettre un avoir) ; mentions du vendeur : forme juridique toujours (« EI » pour un
  entrepreneur individuel), capital et RCS pour une société. Les avoirs ne sont pas soumis aux contrôles de taux,
  d'exonération et d'échéance (ils reprennent la facture annulée).

- django-accounting-fr : **CAMT.053 lu avec `defusedxml`** (nouvelle dépendance) : DOCTYPE et entités refusés quel que
  soit l'encodage (le contrôle précédent laissait passer un fichier UTF-16).
- **Paramétrage audité** : création, modification (champ par champ, ancienne → nouvelle valeur) et suppression des
  comptes, journaux, taux de TVA, moyens de paiement, exercices et réglages comptables, depuis l'admin, sont tracées
  dans le journal d'audit (`settings_created`, `settings_changed`, `settings_deleted`).
- **CA3** : la page TVA n'affiche par défaut que les écritures validées (donc scellées) ; décocher la case, formulaire
  soumis, inclut les brouillons.
- django-facturation-fr : **plateforme simulée réservée au développement** : proposée seulement si `DEBUG`, ou si
  `INVOICING["ALLOW_SANDBOX"]` vaut `True`. Une installation qui l'avait choisie retombe sur le dépôt manuel.

- django-facturation-fr : **règlements partiels** (`InvoicePayment`, migration 0006) — `api.record_payment(key, facture,
  montant, date, method, reference)` enregistre un règlement total ou partiel, idempotent par clé, borné au solde ;
  un montant négatif annule ou rembourse (jamais de suppression). Les règlements sont inaltérables ; `paid_amount`,
  `balance_due`, `is_paid` et `settled_at` s'en déduisent. La migration transforme chaque facture déjà « acquittée »
  en un règlement unique.
  - Le PDF Factur-X émis ne change pas (empreinte et archivage intacts) ; un **relevé de règlements** (PDF) est établi
    à la demande depuis la page de la facture, qui permet aussi d'enregistrer un règlement (permission
    `invoicing.add_invoicepayment`).
  - XML : `TotalPrepaidAmount` = règlements, `DuePayableAmount` = solde ; conditions de paiement et IBAN tant qu'il
    reste un solde.
  - Plateforme agréée : un statut 212 « Encaissée » par règlement (montant, date, reste dû).
  - E-reporting : encaissements calculés par règlement, ventilés entre les taux de TVA des prestations au prorata de
    leur TTC (écart d'arrondi sur le taux le plus lourd) ; un bloc `Invoice` par date de règlement (le schéma n'admet
    qu'un `Payment` par `Invoice`).
  - Réglage `INVOICING["ON_PAYMENT"]` : fonction appelée après chaque règlement (le projet hôte y passe son écriture
    de banque, `accounting_fr.api.post_payment`) ; `verifier_factures` contrôle que les règlements restent entre 0 et
    le total.

- **Contrôle schematron EN 16931** à chaque émission, sans serveur externe : les règles métier du profil EN 16931
  (règles `factur-x`) s'exécutent dans le processus avec Saxon-HE (`saxonche`, extra `[schematron]`, installé par la CI).
  Réglage `INVOICING["SCHEMATRON"]` : `"auto"` (défaut), `True` (obligatoire), `False` ; une règle bloquante enfreinte
  annule l'émission, les avertissements sont journalisés. Premiers constats corrigés :
  - vendeur sans n° de TVA (franchise en base) : numéro fiscal du vendeur (SIREN, `schemeID="FC"`) ajouté au XML (BR-E-02) ;
  - catégorie O (hors champ de la TVA) : ni n° de TVA du vendeur ou de l'acheteur, ni taux dans le XML (BR-O-02, BR-O-05).

Plus rien dans « Reste à traiter » pour l'audit ; les règles françaises du flux CTC (EXTENDED-CTC-FR) ne sont pas contrôlées.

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
