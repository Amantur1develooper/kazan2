from django.contrib import admin

# Register your models here.


from .models import VehicleLog


@admin.register(VehicleLog)
class VehicleLogAdmin(admin.ModelAdmin):
    list_display = ['created_at', 'action', 'vehicle_name', 'user']
    list_filter = ['action', 'user']
    search_fields = ['vehicle_name', 'changes']
    readonly_fields = [f.name for f in VehicleLog._meta.fields]

    def has_add_permission(self, request):
        return False
