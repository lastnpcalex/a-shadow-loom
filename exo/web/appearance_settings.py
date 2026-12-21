"""Per-Loom appearance settings shared by every browser of this instance.

The look belongs to the Loom, not to one browser profile.  Main reads this file
on page load and writes it when the Studio editor changes a setting.  The file
lives under the instance state root (``EXO_STATE_DIR``), so named Looms keep
separate looks without touching each other or the checkout.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from exo.core.exo_state import state_path
from exo.web import visual_settings

HEX_FIELDS = {
    'customColor', 'customBaseColor', 'customSurfaceColor', 'controlColor',
    'textColor', 'mutedColor', 'borderColor', 'successColor', 'warningColor',
    'errorColor', 'telemetryColor', 'requestColor', 'verifiedColor',
    'configuredColor', 'spinnerColor', 'faviconSpinnerColor', 'clothoSpinnerColor',
    'subagentColor', 'brailleSolidColor', 'brailleColor1', 'brailleColor2',
    'brailleColor3',
}
ENUMS = {
    'theme': {'legacy', 'exoloom', 'studio'},
    'scene': {'reference', 'animated', 'video'},
    'font': {'readable', 'orbitron', 'mono'},
    'color': {'reference', 'original', 'slate', 'sage', 'amber', 'navy',
              'crimson', 'cyan', 'violet', 'ember', 'mint', 'custom'},
    'baseColor': {'obsidian', 'midnight', 'charcoal', 'espresso', 'forest', 'custom'},
    'surfaceTone': {'auto', 'matched', 'contrast', 'custom'},
    'highlight': {'subdued', 'vivid'},
    'ambience': {'flat', 'braille', 'dim', 'full'},
    'brailleScene': {'contours', 'swell', 'aurora', 'peaks', 'blackhole'},
    'brailleGradient': {'solid', 'horizontal', 'vertical', 'intensity'},
    'surface': {'opaque', 'subtle', 'glass', 'ghost'},
    'bgImage': {'none', 'milkyway', 'stars', 'accretion', 'reference', 'custom'},
}
BOOL_FIELDS = {
    'customBorders', 'effectScanlines', 'effectVignette', 'effectGrain',
    'effectAura', 'grid', 'floor', 'stationary', 'blackhole',
    'brailleLoaderShades',
}
NUMBER_FIELDS = {
    'bgOpacity': (0, 100),
    'bgBlur': (0, 25),
    'brailleLoaderOpacity': (0, 100),
    'brailleLoaderShading': (0, 100),
    'brailleLoaderStop1': (0, 90),
    'brailleLoaderStop2': (2, 98),
}
FPS_VALUES = {20, 30, 60}
# The Exoloom look is the default: what a Loom with no saved look starts from and
# what 'Reset appearance' restores. It is the look set on the owner's laptop, and
# the browser copy in static/appearance.js `defaults` must match it
# (tests/test_appearance_defaults_match.py keeps the two in step).
DEFAULTS = {
    'theme': 'exoloom',
    'scene': 'animated',
    'font': 'readable',
    'color': 'reference',
    'customColor': '#00ffff',
    'baseColor': 'obsidian',
    'customBaseColor': '#08090d',
    'surfaceTone': 'auto',
    'customSurfaceColor': '#0c071c',
    'controlColor': '#180e2c',
    'textColor': '#f2edff',
    'mutedColor': '#d0c0e3',
    'borderColor': '#b778ff',
    'customBorders': False,
    'successColor': '#00ffaa',
    'warningColor': '#ffaa00',
    'errorColor': '#ff3355',
    'telemetryColor': '#bba8ce',
    'requestColor': '#ffaa00',
    'verifiedColor': '#4ade80',
    'configuredColor': '#67e8f9',
    'spinnerColor': '#00ffff',
    'faviconSpinnerColor': '#00ffff',
    'clothoSpinnerColor': '#00ffff',
    'subagentColor': '#38bdf8',
    'brailleSolidColor': '#00ffff',
    'highlight': 'subdued',
    'ambience': 'flat',
    'brailleScene': 'contours',
    'brailleGradient': 'solid',
    'brailleColor1': '#75fbfd',
    'brailleColor2': '#75fbfd',
    'brailleColor3': '#a600ff',
    # Alpha of the dim end (colour 1) of the loading art. The baked art has a
    # dark, see-through gas, so less than 100 keeps that depth; 100 is a flat
    # tint where colour 1 fills the shadows.
    'brailleLoaderOpacity': 10,
    # Tone curve of that art: 50 is neutral, higher deepens the shadows so the
    # ring punches, lower lifts the midtones so the gas reads.
    'brailleLoaderShading': 75,
    # Shades of colour 2 by default; three unrelated hues speckle the art.
    'brailleLoaderShades': False,
    # Where each colour sits along the art's brightness: the body of the disk
    # can stay one colour while the flourish takes the brightest dots.
    'brailleLoaderStop1': 63,
    'brailleLoaderStop2': 98,
    'surface': 'opaque',
    'bgImage': 'none',
    'bgUrl': '',
    'bgOpacity': 25,
    'bgBlur': 0,
    'effectScanlines': False,
    'effectVignette': False,
    'effectGrain': False,
    'effectAura': False,
    'grid': False,
    'floor': True,
    'stationary': True,
    'fps': 20,
    'blackhole': True,
    # The published portal scene, the same values as static/exoloom/original-scene.json.
    'sceneProfile': {key: default for key, _label, default, _low, _high in visual_settings.FIELDS},
}
ALL_FIELDS = set(DEFAULTS)
SCENE_DEFAULTS = {key: default for key, _label, default, _low, _high in visual_settings.FIELDS}
_lock = threading.Lock()


def _hex(value):
    return isinstance(value, str) and len(value) == 7 and value.startswith('#') \
        and all(c in '0123456789abcdefABCDEF' for c in value[1:])


def _validate(values: dict) -> dict:
    if not isinstance(values, dict):
        raise ValueError('Appearance settings must be an object')
    # Older saves coupled Clotho to the Loom colour. Preserve that look when
    # the separately editable field is absent.
    if 'clothoSpinnerColor' not in values and _hex(values.get('spinnerColor')):
        values = {**values, 'clothoSpinnerColor': values['spinnerColor']}
    unknown = set(values) - ALL_FIELDS - {'version'}
    if unknown:
        raise ValueError(f'Unknown appearance setting: {sorted(unknown)[0]}')
    result = {}
    for field, default in DEFAULTS.items():
        value = values.get(field, default)
        if field == 'sceneProfile':
            if not isinstance(value, dict):
                raise ValueError('sceneProfile: expected an object')
            value = visual_settings.validate({**SCENE_DEFAULTS, **value}) if value else {}
            result[field] = value
            continue
        if field in ENUMS:
            if not isinstance(value, str) or value not in ENUMS[field]:
                raise ValueError(f'{field}: invalid value')
        elif field in HEX_FIELDS:
            if not _hex(value):
                raise ValueError(f'{field}: expected a six-digit hex colour')
            value = value.lower()
        elif field in BOOL_FIELDS:
            if type(value) is not bool:
                raise ValueError(f'{field}: expected a Boolean')
        elif field in NUMBER_FIELDS:
            low, high = NUMBER_FIELDS[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not (low <= value <= high):
                raise ValueError(f'{field}: expected a number between {low} and {high}')
            value = int(value)
        elif field == 'fps':
            if isinstance(value, bool) or value not in FPS_VALUES:
                raise ValueError('fps: expected 20, 30 or 60')
            value = int(value)
        elif field == 'bgUrl':
            if not isinstance(value, str) or len(value) > 4096 \
                    or any(ord(c) < 32 for c in value):
                raise ValueError('bgUrl: expected a URL or path up to 4096 characters')
        else:
            raise ValueError(f'{field}: unsupported setting')
        result[field] = value
    return result


def load():
    """Return the saved look, or ``None`` when this Loom has none yet.

    ``None`` is deliberate: the first browser with a legacy local appearance
    can migrate it instead of a fresh browser freezing defaults on the server.
    """
    path = state_path('appearance-settings.json')
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        return None
    try:
        return _validate(raw)
    except ValueError:
        return None


def save(values: dict) -> dict:
    value = _validate(values)
    with _lock:
        path = state_path('appearance-settings.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    return value
