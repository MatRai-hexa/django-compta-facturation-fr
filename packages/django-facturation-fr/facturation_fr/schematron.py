"""
Contrôle schematron EN 16931 (règles métier BR-*, BR-CO-*, BR-S-*, etc.) du XML Factur-X, sans serveur externe.

Les règles sont celles fournies par la bibliothèque `factur-x` (fichier XSLT 2 du profil EN 16931, déjà compilé depuis
le schematron officiel) ; elles s'exécutent dans le processus avec Saxon-HE (paquet `saxonche`, extra
`django-facturation-fr[schematron]`). Réglage `INVOICING["SCHEMATRON"]` :

- `"auto"` (défaut) : contrôle si `saxonche` est installé, sinon l'émission continue sans ce contrôle (journalisé) ;
- `True` : contrôle obligatoire, une installation sans `saxonche` ne peut pas émettre ;
- `False` : désactivé.
"""
from __future__ import annotations

import logging
from pathlib import Path
import threading

from lxml import etree

from . import conf

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_state: dict = {}


class SchematronError(Exception):
    """Le XML enfreint une règle du schematron EN 16931 (le message liste les règles)."""


def _rules_file() -> Path:
    import facturx

    return Path(facturx.__file__).parent / "xsd_and_schematron" / "facturx-en16931" / "FACTUR-X_EN16931.xslt"


def available() -> bool:
    try:
        import saxonche  # noqa: F401
    except ImportError:
        return False
    return True


def _executable():
    """Feuille de style compilée une fois par processus (la compilation prend quelques secondes)."""
    if "executable" not in _state:
        from saxonche import PySaxonProcessor

        processor = PySaxonProcessor(license=False)
        _state["processor"] = processor
        _state["executable"] = processor.new_xslt30_processor().compile_stylesheet(stylesheet_file=str(_rules_file()))
    return _state["executable"]


def findings(xml: bytes | str) -> list[tuple[str, str]]:
    """Résultats du schematron : [(« fatal » ou « warning », « [BR-CO-15] message (emplacement) »)]."""
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    with _lock:  # Saxon et sa feuille de style compilée ne sont pas partagés entre threads
        executable = _executable()
        node = _state["processor"].parse_xml(xml_text=xml.decode("utf-8").lstrip("﻿"))
        svrl = executable.transform_to_string(xdm_node=node)
    if not svrl:
        raise SchematronError("Le contrôle schematron n'a rien renvoyé.")
    root = etree.fromstring(svrl.encode("utf-8"))
    result = []
    for item in root.xpath(".//svrl:failed-assert | .//svrl:successful-report", namespaces={"svrl": "http://purl.oclc.org/dsdl/svrl"}):
        text = " ".join(" ".join(" ".join(t.itertext()).split()) for t in item.xpath("*[local-name() = 'text']"))
        result.append((item.get("flag", "fatal"), f"{text} ({item.get('location', '')})"))
    return result


def violations(xml: bytes | str, warnings: bool = False) -> list[str]:
    """Règles enfreintes ; seules les règles bloquantes (`flag="fatal"`) sauf `warnings=True`. Vide : XML conforme."""
    return [text for flag, text in findings(xml) if warnings or flag == "fatal"]


def check(xml: bytes | str) -> bool:
    """
    Contrôle le XML selon le réglage `INVOICING["SCHEMATRON"]`. Retourne True si le contrôle a eu lieu ; lève
    `SchematronError` si une règle est enfreinte (ou si le contrôle est obligatoire et impossible).
    """
    mode = conf.get("SCHEMATRON")
    if mode is False:
        return False
    if not available():
        if mode is True:
            raise SchematronError("Contrôle schematron obligatoire (INVOICING['SCHEMATRON']) : installer `saxonche` "
                                  "(pip install django-facturation-fr[schematron]).")
        logger.info("Contrôle schematron ignoré : `saxonche` n'est pas installé.")
        return False
    results = findings(xml)
    for flag, text in results:
        if flag != "fatal":
            logger.info("Schematron EN 16931 (avertissement) : %s", text)
    errors = [text for flag, text in results if flag == "fatal"]
    if errors:
        raise SchematronError("Le XML Factur-X enfreint le schematron EN 16931 : " + " ; ".join(errors))
    return True
