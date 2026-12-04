"""
Réglages d'intégration, à définir dans le projet hôte (tous facultatifs) :

    INVOICING = {
        # Gabarit des pages de la facturation (doit définir un bloc « content »).
        "BASE_TEMPLATE": "monprojet/base.html",
        # Identité du vendeur : f() -> {"name", "address", "postal_code", "city", "siren", "siret", "vat_number", ...}.
        # Les paramètres de facturation saisis priment sur ces valeurs.
        "SELLER": "monprojet.invoicing.seller",
        # Logo et couleur du PDF : f() -> {"logo_path": chemin ou None, "color": "#RRGGBB"}.
        "BRANDING": "monprojet.invoicing.branding",
        # Lien vers la pièce source : f(document_type, document_id) -> URL ou None.
        "DOCUMENT_URL": "monprojet.invoicing.document_url",
        # Appelés après chaque émission : f(invoice) (ex. comptabilisation, envoi par email).
        "ON_ISSUED": ["monprojet.invoicing.on_issued"],
        "ON_PAYMENT": ["monprojet.invoicing.on_payment"],  # f(payment) après chaque règlement (ex. écriture de banque)
        # Appelés quand une facture fournisseur change de statut : f(incoming, code) (ex. écriture d'achat).
        "ON_RECEIVED_STATUS": ["monprojet.invoicing.on_received_status"],
        # Plateformes agréées supplémentaires (classes héritant de invoicing.platforms.Platform) et leurs options.
        "PLATFORMS": ["monprojet.plateformes.MaPlateforme"],
        "PLATFORM_OPTIONS": {"ma-plateforme": {"api_key": "...", "url": "https://..."}},
        # Taux de TVA admis sur une facture (chaînes ou décimaux) ; par défaut, les taux en vigueur en France.
        "VAT_RATES": ["0", "0.20", "0.10", "0.055", "0.021"],
        # Contrôle schematron EN 16931 du XML (paquet saxonche) : "auto" (si installé), True (obligatoire), False.
        "SCHEMATRON": "auto",
        # Plateforme simulée : proposée seulement si settings.DEBUG, sauf réglage explicite (True/False).
        "ALLOW_SANDBOX": False,
    }
"""
from django.conf import settings
from django.utils.module_loading import import_string

DEFAULTS = {"BASE_TEMPLATE": "invoicing/standalone_base.html", "SELLER": None, "BRANDING": None,
            "DOCUMENT_URL": None, "ON_ISSUED": [], "ON_PAYMENT": [], "ON_RECEIVED_STATUS": [], "PLATFORMS": [], "PLATFORM_OPTIONS": {}, "VAT_RATES": None, "SCHEMATRON": "auto",
            "ALLOW_SANDBOX": None}

# Taux de TVA français : métropole (20, 10, 5,5, 2,1), Corse (13, 0,9, 1,05), DOM (8,5, 2,1, 1,05), exonéré (0)
FRENCH_VAT_RATES = ("0", "0.009", "0.0105", "0.021", "0.055", "0.085", "0.10", "0.13", "0.20")

SELLER_FIELDS = ["name", "legal_form", "capital", "address", "postal_code", "city", "country", "siren", "siret",
                 "vat_number", "rcs", "email", "phone", "iban"]


def get(name):
    return getattr(settings, "INVOICING", {}).get(name, DEFAULTS[name])


def _call(name, *args, default=None):
    path = get(name)
    return import_string(path)(*args) if path else default


def sandbox_allowed() -> bool:
    """La plateforme simulée ne transmet rien : interdite en production (DEBUG désactivé) sauf réglage explicite."""
    allowed = get("ALLOW_SANDBOX")
    return settings.DEBUG if allowed is None else bool(allowed)


def vat_rates():
    """Taux de TVA admis sur une facture : réglage du projet, sinon les taux français."""
    from decimal import Decimal

    return {Decimal(str(rate)).quantize(Decimal("0.0001")) for rate in (get("VAT_RATES") or FRENCH_VAT_RATES)}


def base_template():
    return get("BASE_TEMPLATE")


def seller() -> dict:
    """Vendeur : paramètres de facturation, complétés par le projet ; SIREN déduit du SIRET au besoin."""
    from .models import InvoicingSettings

    conf = InvoicingSettings.get()
    provided = _call("SELLER", default=None) or {}

    def siren_of(source_siren, source_siret):
        digits = "".join(c for c in (source_siret or "") if c.isdigit())
        return source_siren or (digits[:9] if len(digits) == 14 else "")

    data = {key: getattr(conf, f"seller_{key}", "") or provided.get(key, "") for key in SELLER_FIELDS}
    data["country"] = data["country"] or "FR"
    # Le SIREN suit le SIRET de la même source : un SIRET saisi dans les paramètres l'emporte sur le projet
    data["siren"] = (siren_of(conf.seller_siren, conf.seller_siret)
                     or siren_of(provided.get("siren", ""), provided.get("siret", "")))
    return data


def branding() -> dict:
    return {"logo_path": None, "color": "#1f2937", **(_call("BRANDING", default=None) or {})}


def document_url(document_type, document_id):
    return _call("DOCUMENT_URL", document_type, document_id) if document_type else None


def on_issued(invoice):
    for path in get("ON_ISSUED"):
        import_string(path)(invoice)


def on_payment(payment):
    for path in get("ON_PAYMENT"):
        import_string(path)(payment)


def on_received_status(incoming, code):
    for path in get("ON_RECEIVED_STATUS"):
        import_string(path)(incoming, code)
