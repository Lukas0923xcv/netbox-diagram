from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models

FACE_FRONT = 'front'
FACE_REAR = 'rear'
FACE_CHOICES = (
    (FACE_FRONT, 'Front'),
    (FACE_REAR, 'Rear'),
)

PERCENT = [MinValueValidator(0), MaxValueValidator(100)]


class PanelImage(models.Model):
    """
    Bild der Front- oder Rückseite eines Device-Types. Die Port-Positionen gelten
    für alle Devices dieses Typs.
    """
    device_type = models.ForeignKey(
        to='dcim.DeviceType',
        on_delete=models.CASCADE,
        related_name='+',
    )
    face = models.CharField(max_length=10, choices=FACE_CHOICES, default=FACE_FRONT)
    image = models.FileField(
        upload_to='port-vlan-view/',
        blank=True,
        validators=[FileExtensionValidator(['svg', 'png', 'jpg', 'jpeg', 'webp', 'gif'])],
        help_text='Leer lassen, um das Front-/Rear-Bild des Device-Types zu verwenden',
    )
    port_width = models.FloatField(default=3.0, validators=PERCENT)
    port_height = models.FloatField(default=12.0, validators=PERCENT)
    created = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('device_type', 'face')
        constraints = (
            models.UniqueConstraint(fields=('device_type', 'face'), name='port_vlan_view_unique_panel'),
        )

    def __str__(self):
        return f'{self.device_type} ({self.get_face_display()})'

    @property
    def image_url(self):
        if self.image:
            return self.image.url
        dt_image = self.device_type.front_image if self.face == FACE_FRONT else self.device_type.rear_image
        return dt_image.url if dt_image else None


class PortPosition(models.Model):
    """
    Position eines Ports auf dem Panel-Bild. x/y sind der Mittelpunkt in % des Bildes.
    Der Port wird über den Interface-Namen mit dem Device verknüpft.
    """
    panel = models.ForeignKey(PanelImage, on_delete=models.CASCADE, related_name='positions')
    # Interface-Name oder "#N" = N-tes physisches Interface des Devices
    interface_name = models.CharField(max_length=64)
    x = models.FloatField(validators=PERCENT)
    y = models.FloatField(validators=PERCENT)
    # Eigene Grösse (z. B. aus SVG). Leer = Grösse des Panels
    width = models.FloatField(null=True, blank=True, validators=PERCENT)
    height = models.FloatField(null=True, blank=True, validators=PERCENT)

    class Meta:
        ordering = ('panel', 'interface_name')
        constraints = (
            models.UniqueConstraint(fields=('panel', 'interface_name'), name='port_vlan_view_unique_position'),
        )

    def __str__(self):
        return f'{self.interface_name} @ {self.x:.1f}/{self.y:.1f}'
