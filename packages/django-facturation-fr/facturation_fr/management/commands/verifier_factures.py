"""Contrôle des factures émises : PDF conforme à son empreinte, numérotation continue et chronologique."""
import hashlib

from django.core.management.base import BaseCommand, CommandError

from ...models import Invoice


def verify() -> list[str]:
    """Anomalies trouvées (liste vide : tout est conforme)."""
    errors, last = [], {}
    for invoice in Invoice.objects.order_by("number"):
        if invoice.pdf_sha256:
            try:
                with invoice.pdf.open("rb") as handle:
                    digest = hashlib.sha256(handle.read()).hexdigest()
            except (OSError, ValueError):
                errors.append(f"{invoice.number} : PDF introuvable.")
            else:
                if digest != invoice.pdf_sha256:
                    errors.append(f"{invoice.number} : PDF modifié depuis l'émission (empreinte différente).")
        paid = invoice.paid_amount
        if paid < 0 or paid > invoice.total_ttc:
            errors.append(f"{invoice.number} : règlements de {paid} pour un total de {invoice.total_ttc}.")
        prefix, _, serial = invoice.number.rpartition("-")
        if not serial.isdigit():
            continue
        number = int(serial)
        previous = last.get(prefix)
        if previous:
            if number != previous[0] + 1:
                errors.append(f"{prefix} : numérotation discontinue entre {previous[0]} et {number}.")
            if invoice.issue_date < previous[1]:
                errors.append(f"{invoice.number} : datée du {invoice.issue_date:%d/%m/%Y}, avant la facture précédente "
                              f"de la série ({previous[1]:%d/%m/%Y}).")
        elif number != 1:
            errors.append(f"{prefix} : la série commence au numéro {number}.")
        last[prefix] = (number, invoice.issue_date)
    return errors


class Command(BaseCommand):
    help = "Vérifie les factures émises (empreinte des PDF, numérotation continue et chronologique, règlements)."

    def handle(self, *args, **options):
        errors = verify()
        if not errors:
            self.stdout.write(self.style.SUCCESS(f"{Invoice.objects.count()} facture(s) conforme(s)."))
            return
        for error in errors:
            self.stdout.write(self.style.ERROR(error))
        raise CommandError(f"{len(errors)} anomalie(s).")
