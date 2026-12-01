from django.urls import path
from . import views

urlpatterns = [
    path('',              views.vehicle_list,   name='vehicle_list'),
    path('export/',       views.vehicle_export_excel, name='vehicle_export_excel'),
    path('history/',      views.vehicle_history, name='vehicle_history'),
    path('<int:pk>/history/', views.vehicle_history, name='vehicle_history_item'),
    path('import/',       views.vehicle_import, name='vehicle_import'),
    path('add/',          views.vehicle_create, name='vehicle_create'),
    path('<int:pk>/edit/',   views.vehicle_edit,   name='vehicle_edit'),
    path('<int:pk>/delete/',      views.vehicle_delete,      name='vehicle_delete'),
    path('<int:pk>/toggle-sold/', views.vehicle_toggle_sold, name='vehicle_toggle_sold'),
]
