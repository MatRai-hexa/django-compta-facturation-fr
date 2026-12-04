from django.contrib import admin

from .models import Invoice, InvoiceLine, InvoicePayment, InvoicingSettings


class LineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False
    readonly_fields = [f.name for f in InvoiceLine._meta.fields]


class PaymentInline(admin.TabularInline):
    """Règlements : consultation ici ; l'enregistrement passe par `api.record_payment` ou la page de la facture."""

    model = InvoicePayment
    extra = 0
    can_delete = False
    fields = ["date", "amount", "method", "reference", "reported"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("number", "kind", "issue_date", "buyer_name", "total_ttc", "paid_amount")
    list_filter = ("kind",)
    search_fields = ("number", "buyer_name", "buyer_email")
    inlines = [LineInline, PaymentInline]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in Invoice._meta.fields]

    @admin.display(description="Réglé")
    def paid_amount(self, obj):
        return obj.paid_amount

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False  # consultation seule : une facture émise ne se modifie pas (avoir)

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(InvoicingSettings)
