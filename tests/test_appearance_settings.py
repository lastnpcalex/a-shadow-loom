"""Per-Loom appearance storage: validation, defaults and round-trip."""
import pytest

from exo.web import appearance_settings


def _values(**patch):
    return {**appearance_settings.DEFAULTS, **patch}


def test_round_trip_uses_the_instance_state_root(tmp_path, monkeypatch):
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path))
    assert appearance_settings.load() is None

    saved = appearance_settings.save(_values(
        theme='studio', color='custom', customColor='#123456',
        subagentColor='#ABCDEF', blackhole=False, floor=False,
        sceneProfile={'look.disk_tilt': 8}, brailleLoaderOpacity=40,
        brailleLoaderShading=80,
    ))

    assert saved['theme'] == 'studio'
    assert saved['customColor'] == '#123456'
    assert saved['subagentColor'] == '#abcdef'
    assert saved['blackhole'] is False
    assert saved['floor'] is False
    assert saved['brailleLoaderOpacity'] == 40
    assert saved['brailleLoaderShading'] == 80
    assert saved['sceneProfile']['look.disk_tilt'] == 8
    assert appearance_settings.load() == saved
    assert (tmp_path / 'appearance-settings.json').is_file()
    assert not (tmp_path / 'appearance-settings.json.tmp').exists()
    # The saved file is readable JSON, not a browser-local blob.
    assert '"theme": "studio"' in (tmp_path / 'appearance-settings.json').read_text(encoding='utf-8')


@pytest.mark.parametrize('patch', [
    {'theme': 'neon'},
    {'theme': ['studio']},
    {'customColor': 'cyan'},
    {'bgOpacity': 101},
    {'bgUrl': 'https://example.test/\nnext'},
    {'blackhole': 'yes'},
    {'sceneProfile': {'look.disk_tilt': 999}},
    {'brailleLoaderOpacity': 101},
    {'brailleLoaderOpacity': 'dim'},
    {'brailleLoaderShading': 101},
    {'brailleLoaderShading': -1},
    {'unexpected': True},
])
def test_invalid_values_are_rejected(tmp_path, monkeypatch, patch):
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path))
    with pytest.raises(ValueError):
        appearance_settings.save(_values(**patch))
    assert not (tmp_path / 'appearance-settings.json').exists()


def test_corrupt_file_is_treated_as_missing(tmp_path, monkeypatch):
    monkeypatch.setenv('EXO_STATE_DIR', str(tmp_path))
    (tmp_path / 'appearance-settings.json').write_text('{not json', encoding='utf-8')
    assert appearance_settings.load() is None
