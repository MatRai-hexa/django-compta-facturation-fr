# TVA 8,5 % (DOM : Guadeloupe, Martinique, La Réunion) ajoutée au plan par défaut : compte 445715 et taux, sur une
# comptabilité existante. Rien n'est modifié si le compte ou le taux existent déjà.

from decimal import Decimal

from django.db import migrations


def add_rate(apps, schema_editor):
    Account = apps.get_model("accounting", "Account")
    VATRate = apps.get_model("accounting", "VATRate")
    if not Account.objects.exists():
        return
    account, _ = Account.objects.get_or_create(code="445715", defaults={"name": "TVA collectée 8,5 % (DOM)",
                                                                        "account_type": "liability"})
    VATRate.objects.get_or_create(rate=Decimal("0.0850"), defaults={"label": "TVA 8,5 % (DOM)",
                                                                    "collected_account": account})


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0016_territoires_acomptes"),
    ]

    operations = [
        migrations.RunPython(add_rate, migrations.RunPython.noop),
    ]
