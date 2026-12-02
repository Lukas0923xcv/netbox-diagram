from django.urls import path

from . import views

urlpatterns = [
    path('', views.PanelListView.as_view(), name='panel_list'),
    path('device-types/<int:pk>/editor/', views.PanelEditorView.as_view(), name='panel_editor'),
    path('panels/<int:pk>/positions/', views.PanelPositionsView.as_view(), name='panel_positions'),
    path('jobs/<int:pk>/status/', views.JobStatusView.as_view(), name='job_status'),
    path('devices/<int:pk>/refresh/', views.DeviceRefreshView.as_view(), name='device_refresh'),
    path('devices/<int:pk>/sync-interfaces/', views.DeviceSyncInterfacesView.as_view(), name='device_sync_interfaces'),
    path('panels/<int:pk>/delete/', views.PanelDeleteView.as_view(), name='panel_delete'),
]
