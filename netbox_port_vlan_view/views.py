import json

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import View

from dcim.models import Device, DeviceType, Interface, InterfaceTemplate
from netbox.plugins import get_plugin_config
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from .models import FACE_CHOICES, FACE_FRONT, FACE_REAR, PanelImage, PortPosition
from .svg_import import SvgPortError, parse_svg_ports
from .utils import PLUGIN, interface_data, panel_dict, physical_interface_names, resolve_name

EDIT_PERMISSION = 'dcim.change_devicetype'


def _panels_for(device_type):
    return list(
        PanelImage.objects.filter(device_type=device_type)
        .select_related('device_type')
        .prefetch_related('positions')
        .order_by('face')
    )


#
# Device-Tab
#

@register_model_view(Device, 'portvlan', path='port-vlan')
class DevicePortVlanView(generic.ObjectView):
    queryset = Device.objects.select_related('device_type')
    template_name = 'netbox_port_vlan_view/device_tab.html'
    tab = ViewTab(
        label='Port VLANs',
        permission='dcim.view_interface',
        weight=1550,
    )

    def get_extra_context(self, request, instance):
        interfaces = list(
            Interface.objects.restrict(request.user, 'view')
            .filter(device=instance)
            .select_related('untagged_vlan', 'qinq_svlan')
            .prefetch_related('tagged_vlans', 'ip_addresses__vrf')
        )
        ports, vlans = interface_data(interfaces)
        physical = physical_interface_names(interfaces)
        style = request.GET.get('style') or get_plugin_config(PLUGIN, 'style') or 'b'
        if style not in ('a', 'b', 'c'):
            style = 'b'
        panels = [p for p in _panels_for(instance.device_type) if p.image_url]
        panel_data = [panel_dict(p) for p in panels]
        for p in panel_data:
            for pos in p['positions']:
                pos['resolved'] = resolve_name(pos['name'], physical)

        placed = {pos['resolved'] for p in panel_data for pos in p['positions']}
        unplaced = [n for n in physical if n not in placed]

        return {
            'panels': panel_data,
            'unplaced': unplaced,
            'missing_interfaces': missing_interface_names(instance),
            'refresh_available': _refresh_script(instance) is not None and request.user.has_perm('extras.run_script'),
            'style': style,
            'interface_count': len(interfaces),
            'can_add_interfaces': request.user.has_perm('dcim.add_interface'),
            'view_data': {
                'panels': panel_data,
                'ports': ports,
                'vlans': vlans,
                'no_vlan_color': get_plugin_config(PLUGIN, 'no_vlan_color'),
                'selected_vlan': request.GET.get('vlan', ''),
            },
            'can_edit': request.user.has_perm(EDIT_PERMISSION),
            'faces': FACE_CHOICES,
        }


@register_model_view(DeviceType, 'portlayout', path='port-layout')
class DeviceTypePortLayoutView(generic.ObjectView):
    queryset = DeviceType.objects.all()
    template_name = 'netbox_port_vlan_view/devicetype_tab.html'
    tab = ViewTab(
        label='Port Layout',
        badge=lambda obj: PanelImage.objects.filter(device_type=obj).count() or None,
        weight=1550,
    )

    def get_extra_context(self, request, instance):
        panels = {p.face: p for p in _panels_for(instance)}
        faces = [
            {'value': value, 'label': label, 'panel': panels.get(value),
             'data': panel_dict(panels[value]) if value in panels and panels[value].image_url else None}
            for value, label in FACE_CHOICES
        ]
        return {
            'faces': faces,
            'faces_json': [f['data'] for f in faces],
            'device_count': Device.objects.filter(device_type=instance).count(),
            'can_edit': request.user.has_perm(EDIT_PERMISSION),
        }


#
# Button «Von UniFi aktualisieren»: startet das Sync-Script sofort
#

def _refresh_script(device):
    """Script-Objekt für den Refresh-Button oder None, wenn nicht konfiguriert/vorhanden/passend."""
    ref = get_plugin_config(PLUGIN, 'refresh_script')
    tag = get_plugin_config(PLUGIN, 'refresh_tag')
    if not ref or '.' not in ref:
        return None
    if tag and not device.tags.filter(slug=tag).exists():
        return None
    from extras.models import Script
    module_name, class_name = ref.rsplit('.', 1)
    scripts = Script.objects.filter(name=class_name).select_related('module')
    # Bevorzugt das Modul mit genau diesem Dateinamen, sonst jedes Modul mit dieser Klasse
    # (der Browser benennt doppelte Downloads um, z. B. "unifi_switch_sync (2).py")
    exact = [s for s in scripts if s.module.python_name == module_name]
    found = exact or list(scripts)
    return found[0] if found else None


class DeviceRefreshView(LoginRequiredMixin, View):
    def post(self, request, pk):
        from django.http import HttpResponseForbidden
        from extras.jobs import ScriptJob
        from extras.scripts import prepare_script_form
        from utilities.request import copy_safe_request
        from utilities.rqworker import any_workers_for_queue

        device = get_object_or_404(Device.objects.restrict(request.user, 'view'), pk=pk)
        back = reverse('dcim:device_portvlan', kwargs={'pk': device.pk})
        wants_json = request.headers.get('Accept', '').startswith('application/json')

        def fail(msg):
            if wants_json:
                return JsonResponse({'error': msg}, status=400)
            messages.error(request, msg)
            return redirect(back)

        script = _refresh_script(device)
        if script is None:
            return fail('Das Sync-Script ist nicht vorhanden (Einstellung refresh_script).')
        if not request.user.has_perm('extras.run_script', obj=script):
            return HttpResponseForbidden()
        if not any_workers_for_queue('default'):
            return fail('Kein RQ-Worker aktiv, das Script kann nicht laufen.')

        form = prepare_script_form(script.python_class(), {'_commit': 'on'})
        if not form.is_valid():
            return fail('Das Sync-Script braucht Eingaben und kann nicht per Button gestartet werden.')
        data = form.cleaned_data
        job = ScriptJob.enqueue(
            instance=script,
            user=request.user,
            schedule_at=data.pop('_schedule_at', None),
            interval=data.pop('_interval', None),
            notifications=data.pop('_notifications', None),
            data=data,
            request=copy_safe_request(request),
            job_timeout=script.python_class.job_timeout,
            commit=data.pop('_commit', True),
        )
        if request.headers.get('Accept', '').startswith('application/json'):
            return JsonResponse({'job': job.pk, 'status_url': reverse('plugins:netbox_port_vlan_view:job_status', kwargs={'pk': job.pk})})
        return redirect('extras:script_result', job_pk=job.pk)


class JobStatusView(LoginRequiredMixin, View):
    """Status eines vom Button gestarteten Jobs (nur eigene Jobs)."""
    def get(self, request, pk):
        from core.models import Job
        job = get_object_or_404(Job, pk=pk, user=request.user)
        return JsonResponse({
            'status': job.status,
            'finished': job.status in ('completed', 'failed', 'errored'),
            'ok': job.status == 'completed',
            'result_url': reverse('extras:script_result', kwargs={'job_pk': job.pk}),
        })


#
# Fehlende Interfaces aus dem Device-Type anlegen
#

def _missing_templates(device):
    existing = set(Interface.objects.filter(device=device).values_list('name', flat=True))
    result = []
    for tpl in InterfaceTemplate.objects.filter(device_type=device.device_type):
        iface = tpl.instantiate(device=device)
        if iface.name not in existing:
            result.append(iface)
    return result


def missing_interface_names(device):
    return [i.name for i in _missing_templates(device)]


class DeviceSyncInterfacesView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Legt Interfaces an, die im Device-Type als Template existieren, auf dem Device aber fehlen.
    Es wird nichts gelöscht oder umbenannt."""
    permission_required = 'dcim.add_interface'
    template_name = 'netbox_port_vlan_view/sync_interfaces.html'

    def _device(self, request, pk):
        return get_object_or_404(Device.objects.restrict(request.user, 'view'), pk=pk)

    def get(self, request, pk):
        device = self._device(request, pk)
        return render(request, self.template_name, {
            'object': device,
            'missing': _missing_templates(device),
            'return_url': reverse('dcim:device_portvlan', kwargs={'pk': device.pk}),
        })

    def post(self, request, pk):
        device = self._device(request, pk)
        missing = _missing_templates(device)
        created, errors = [], []
        with transaction.atomic():
            for iface in missing:
                try:
                    iface.full_clean()
                    iface.save()
                    created.append(iface.name)
                except Exception as e:  # noqa: BLE001 - Fehler pro Interface melden, Rest weiter anlegen
                    errors.append(f'{iface.name}: {e}')
        if created:
            messages.success(request, f'{len(created)} Interfaces angelegt: {", ".join(created)}')
        for err in errors:
            messages.error(request, err)
        if not created and not errors:
            messages.info(request, 'Es fehlen keine Interfaces.')
        return redirect(reverse('dcim:device_portvlan', kwargs={'pk': device.pk}))


#
# Editor
#

class PanelImageForm(forms.ModelForm):
    class Meta:
        model = PanelImage
        fields = ('image',)


class PanelEditorView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """
    Bild für eine Seite eines Device-Types hochladen und Ports per Klick platzieren.
    URL-Parameter: ?face=front|rear&device=<id> (Device nur für Interface-Namen und Rücksprung)
    """
    permission_required = EDIT_PERMISSION
    template_name = 'netbox_port_vlan_view/editor.html'

    def _context(self, request, device_type):
        face = request.GET.get('face', FACE_FRONT)
        if face not in (FACE_FRONT, FACE_REAR):
            face = FACE_FRONT
        device = None
        if request.GET.get('device'):
            device = Device.objects.restrict(request.user, 'view').filter(
                pk=request.GET['device'], device_type=device_type
            ).first()
        panel = (
            PanelImage.objects.filter(device_type=device_type, face=face)
            .prefetch_related('positions').first()
        )

        # Interface-Namen: Templates des Device-Types plus die Interfaces des Devices
        names = list(
            InterfaceTemplate.objects.filter(device_type=device_type).values_list('name', flat=True)
        )
        if device:
            names += list(Interface.objects.filter(device=device).values_list('name', flat=True))
        if panel:
            names += [p.interface_name for p in panel.positions.all()]
        # Reihenfolge wie in NetBox (natürliche Sortierung über den Interface-Manager)
        order = {n: i for i, n in enumerate(
            Interface.objects.filter(device=device).values_list('name', flat=True)
        )} if device else {}
        names = sorted(set(names), key=lambda n: (order.get(n, 10 ** 6), _natural_key(n)))

        if device:
            physical = physical_interface_names(Interface.objects.filter(device=device))
        else:
            from dcim.constants import NONCONNECTABLE_IFACE_TYPES
            physical = list(
                InterfaceTemplate.objects.filter(device_type=device_type)
                .exclude(type__in=NONCONNECTABLE_IFACE_TYPES).values_list('name', flat=True)
            )
        index_map = {f'#{i + 1}': n for i, n in enumerate(physical)}

        dt_has_image = bool(device_type.front_image if face == FACE_FRONT else device_type.rear_image)
        return {
            'device_type': device_type,
            'device': device,
            'face': face,
            'faces': FACE_CHOICES,
            'panel': panel,
            'form': PanelImageForm(instance=panel),
            'dt_has_image': dt_has_image,
            'editor_data': {
                'panel': panel_dict(panel) if panel and panel.image_url else None,
                'interfaces': names,
                'index_map': index_map,
                'default_port_width': get_plugin_config(PLUGIN, 'default_port_width'),
                'default_port_height': get_plugin_config(PLUGIN, 'default_port_height'),
            },
            'return_url': (
                reverse('dcim:device_portvlan', kwargs={'pk': device.pk}) if device
                else reverse('dcim:devicetype_portlayout', kwargs={'pk': device_type.pk})
            ),
        }

    def get(self, request, pk):
        device_type = get_object_or_404(DeviceType, pk=pk)
        return render(request, self.template_name, self._context(request, device_type))

    def post(self, request, pk):
        """Bild hochladen oder ersetzen."""
        device_type = get_object_or_404(DeviceType, pk=pk)
        ctx = self._context(request, device_type)
        panel = ctx['panel'] or PanelImage(
            device_type=device_type,
            face=ctx['face'],
            port_width=get_plugin_config(PLUGIN, 'default_port_width'),
            port_height=get_plugin_config(PLUGIN, 'default_port_height'),
        )
        use_dt_image = request.POST.get('use_devicetype_image') == '1'
        form = PanelImageForm(request.POST, request.FILES, instance=panel)
        if form.is_valid():
            if use_dt_image:
                if not ctx['dt_has_image']:
                    messages.error(request, 'Der Device-Type hat für diese Seite kein Bild.')
                    return redirect(request.get_full_path())
                if panel.image:
                    panel.image.delete(save=False)
                panel.image = ''
            elif not request.FILES.get('image'):
                messages.error(request, 'Bitte eine Bilddatei auswählen.')
                return redirect(request.get_full_path())
            svg_ports = []
            upload = request.FILES.get('image')
            if not use_dt_image and upload and upload.name.lower().endswith('.svg'):
                try:
                    upload.seek(0)
                    svg_ports, warnings = parse_svg_ports(upload.read())
                    upload.seek(0)
                    for w in warnings[:5]:
                        messages.warning(request, f'SVG: {w}')
                except SvgPortError as e:
                    messages.warning(request, f'Ports aus SVG nicht übernommen: {e}')
            with transaction.atomic():
                panel.save()
                if svg_ports:
                    panel.positions.all().delete()
                    PortPosition.objects.bulk_create([
                        PortPosition(panel=panel, interface_name=p['name'], x=p['x'], y=p['y'],
                                     width=p['width'], height=p['height'])
                        for p in svg_ports
                    ])
            if svg_ports:
                messages.success(request, f'Bild gespeichert, {len(svg_ports)} Ports aus dem SVG übernommen.')
            else:
                messages.success(request, 'Bild gespeichert. Jetzt die Ports platzieren.')
            return redirect(request.get_full_path())
        ctx['form'] = form
        return render(request, self.template_name, ctx)


class PanelPositionsView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Speichert alle Port-Positionen eines Panels (JSON, ersetzt den bisherigen Stand)."""
    permission_required = EDIT_PERMISSION
    raise_exception = True

    def post(self, request, pk):
        panel = get_object_or_404(PanelImage, pk=pk)
        try:
            data = json.loads(request.body)
            width = float(data['port_width'])
            height = float(data['port_height'])
            positions = [
                (str(p['name'])[:64], float(p['x']), float(p['y']),
                 float(p['width']) if p.get('width') is not None else None,
                 float(p['height']) if p.get('height') is not None else None)
                for p in data['positions']
            ]
        except (ValueError, KeyError, TypeError):
            return HttpResponseBadRequest('Ungültige Daten')

        clamp = lambda v: max(0.0, min(100.0, v))  # noqa: E731
        with transaction.atomic():
            panel.port_width = clamp(width)
            panel.port_height = clamp(height)
            panel.save()
            panel.positions.all().delete()
            seen = set()
            objs = []
            for name, x, y, w, h in positions:
                if name and name not in seen:
                    seen.add(name)
                    objs.append(PortPosition(
                        panel=panel, interface_name=name, x=clamp(x), y=clamp(y),
                        width=clamp(w) if w is not None else None,
                        height=clamp(h) if h is not None else None,
                    ))
            PortPosition.objects.bulk_create(objs)
        return JsonResponse({'saved': len(objs)})


class PanelDeleteView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = EDIT_PERMISSION

    def post(self, request, pk):
        panel = get_object_or_404(PanelImage, pk=pk)
        if panel.image:
            panel.image.delete(save=False)
        panel.delete()
        messages.success(request, 'Panel gelöscht.')
        return redirect(request.POST.get('return_url') or reverse('plugins:netbox_port_vlan_view:panel_list'))


class PanelListView(LoginRequiredMixin, View):
    def get(self, request):
        panels = PanelImage.objects.select_related('device_type__manufacturer').prefetch_related('positions')
        return render(request, 'netbox_port_vlan_view/panel_list.html', {
            'panels': panels,
            'can_edit': request.user.has_perm(EDIT_PERMISSION),
        })


def _natural_key(name):
    import re
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', name)]
