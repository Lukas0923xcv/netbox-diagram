"""
Liest Port-Quadrate aus einem SVG.

Ein Port wird im SVG als <rect> mit einem der folgenden Attribute markiert:
  data-port="1"                      -> 1. physisches Interface des Devices (Reihenfolge wie in NetBox)
  data-interface="GigabitEthernet0/1" -> Interface mit genau diesem Namen

Transformationen (translate, scale, matrix) an Gruppen und am Rect werden berücksichtigt.
"""
import math
import re
import xml.etree.ElementTree as ET

MAX_SVG_SIZE = 5 * 1024 * 1024

_NUM = r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?'


class SvgPortError(ValueError):
    pass


def _num(value, default=0.0):
    if value is None:
        return default
    m = re.match(_NUM, value.strip())
    return float(m.group(0)) if m else default


def _mul(a, b):
    # Affine Matrix (a, b, c, d, e, f) wie in SVG
    a1, b1, c1, d1, e1, f1 = a
    a2, b2, c2, d2, e2, f2 = b
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _parse_transform(value):
    m_total = IDENTITY
    if not value:
        return m_total
    for name, args in re.findall(r'(\w+)\s*\(([^)]*)\)', value):
        nums = [float(n) for n in re.findall(_NUM, args)]
        if name == 'translate':
            tx = nums[0] if nums else 0
            ty = nums[1] if len(nums) > 1 else 0
            m = (1, 0, 0, 1, tx, ty)
        elif name == 'scale':
            sx = nums[0] if nums else 1
            sy = nums[1] if len(nums) > 1 else sx
            m = (sx, 0, 0, sy, 0, 0)
        elif name == 'matrix' and len(nums) == 6:
            m = tuple(nums)
        elif name == 'rotate' and nums:
            r = math.radians(nums[0])
            m = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
            if len(nums) == 3:
                cx, cy = nums[1], nums[2]
                m = _mul(_mul((1, 0, 0, 1, cx, cy), m), (1, 0, 0, 1, -cx, -cy))
        else:
            continue
        m_total = _mul(m_total, m)
    return m_total


def _apply(m, x, y):
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def parse_svg_ports(content):
    """
    Gibt (ports, warnings) zurück. ports ist eine Liste von Dicts:
    {'name': '#1' oder Interface-Name, 'x', 'y', 'width', 'height'} in Prozent des Bildes.
    """
    if isinstance(content, bytes):
        if len(content) > MAX_SVG_SIZE:
            raise SvgPortError('SVG ist grösser als 5 MB')
        content = content.decode('utf-8', errors='replace')
    if '<!DOCTYPE' in content or '<!ENTITY' in content:
        raise SvgPortError('SVG mit DOCTYPE/ENTITY wird aus Sicherheitsgründen nicht ausgewertet')
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise SvgPortError(f'SVG konnte nicht gelesen werden: {e}')
    if _local(root.tag) != 'svg':
        raise SvgPortError('Datei ist kein SVG')

    viewbox = root.get('viewBox')
    if viewbox:
        vb = [float(n) for n in re.findall(_NUM, viewbox)]
        if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
            raise SvgPortError('Ungültige viewBox')
        vx, vy, vw, vh = vb
    else:
        vx, vy = 0.0, 0.0
        vw, vh = _num(root.get('width')), _num(root.get('height'))
        if vw <= 0 or vh <= 0:
            raise SvgPortError('SVG braucht eine viewBox oder width/height')

    ports, warnings, seen = [], [], set()

    def walk(el, matrix):
        matrix = _mul(matrix, _parse_transform(el.get('transform')))
        port = el.get('data-port')
        iface = el.get('data-interface')
        if (port or iface) and _local(el.tag) == 'rect':
            if iface:
                name = iface.strip()
            elif port.strip().isdigit() and int(port) > 0:
                name = f'#{int(port)}'
            else:
                warnings.append(f'data-port="{port}" ist keine Zahl ab 1, ignoriert')
                name = None
            if name and name in seen:
                warnings.append(f'Port {name} kommt mehrfach vor, nur der erste wird verwendet')
            elif name:
                seen.add(name)
                x, y = _num(el.get('x')), _num(el.get('y'))
                w, h = _num(el.get('width')), _num(el.get('height'))
                corners = [_apply(matrix, px, py) for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
                xs = [c[0] for c in corners]
                ys = [c[1] for c in corners]
                x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
                ports.append({
                    'name': name,
                    'x': round(((x0 + x1) / 2 - vx) / vw * 100, 3),
                    'y': round(((y0 + y1) / 2 - vy) / vh * 100, 3),
                    'width': round((x1 - x0) / vw * 100, 3),
                    'height': round((y1 - y0) / vh * 100, 3),
                })
        elif (port or iface):
            warnings.append(f'<{_local(el.tag)}> mit data-port/data-interface wird ignoriert, nur <rect> wird ausgewertet')
        for child in el:
            walk(child, matrix)

    walk(root, IDENTITY)
    return ports, warnings
