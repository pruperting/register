"""Homer tiles: only Register's own blocks may change in config.yml."""
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import homer_sync
import register

CONFIG = '''---
# hand-written header comment
title: "Lab"
connectivityCheck: true
message:
  content: |
    Estate notes
services:
  - name: "Media"
    icon: "fas fa-music"
    items:
      - name: "Navidrome"   # keep me
        tag: "optiflex"
        url: "http://192.168.1.47:4533/"
        target: "_blank"

  # Home comment
  - name: "Weather"
    items:
      - name: "Bristol"
        type: "OpenWeather"
        apikey: "not-a-real-key"
  - name: "Empty"
    items:
links:
  - name: "Immich"
    url: "http://192.168.1.47:2283"
'''


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(register, 'VAULT_PATH', tmp_path / 'vault')
    for name in ('Demo', 'Zebra'):
        d = tmp_path / 'vault' / 'projects' / name
        (d / 'handoffs').mkdir(parents=True)
        (d / '_project.md').write_text('---\nstatus: building\ncustom: keep\n---\nnotes\n')
    cfg = tmp_path / 'homer' / 'assets' / 'config.yml'
    cfg.parent.mkdir(parents=True)
    cfg.write_text(CONFIG)
    monkeypatch.setattr(homer_sync, 'CONFIG_PATH', cfg)
    monkeypatch.setattr(homer_sync, 'BACKUP_DIR', tmp_path / 'homer' / 'backups')
    register.invalidate()
    yield cfg
    register.invalidate()


def body(**kw):
    return {'url': 'http://192.168.1.47:5070/', 'description': 'Loops: "stems" # & more',
            'homer_group': 'Media', **kw}


def items(cfg, group):
    return next(g['items'] for g in yaml.safe_load(cfg.read_text())['services'] if g['name'] == group)


def test_add_edit_move_remove_round_trip(lab):
    c = app.app.test_client()
    assert c.post('/api/homer/Demo', json=body()).get_json()['changed'] is True
    tile = items(lab, 'Media')[-1]
    assert (tile['name'], tile['subtitle'], tile['target']) == ('Demo', 'Loops: "stems" # & more', '_blank')
    assert '# keep me' in lab.read_text() and '# Home comment' in lab.read_text()
    assert homer_sync.sync()['changed'] is False
    assert c.post('/api/homer/Zebra', json=body(url='http://192.168.1.47:1/')).status_code == 200
    assert [i['name'] for i in items(lab, 'Media')] == ['Navidrome', 'Demo', 'Zebra']
    for group in ('Weather', 'Empty'):
        assert c.post('/api/homer/Demo', json=body(homer_group=group)).status_code == 200
        assert items(lab, group)[-1]['name'] == 'Demo'
        assert len(items(lab, 'Media')) == 2
    c.delete('/api/homer/Demo')
    c.delete('/api/homer/Zebra')
    assert lab.read_text() == CONFIG
    text = (register.project_dir('Demo') / '_project.md').read_text()
    assert 'custom: keep' in text and 'notes' in text and '5070' in text


def test_archive_and_rename_follow(lab):
    homer_sync.save('Demo', body(homer_name='Demo'))
    assert register.rename('Demo', 'Loopy')['status'] == 'ok'
    homer_sync.sync()
    assert items(lab, 'Media')[-1]['name'] == 'Loopy'
    register.set_archived('Loopy', True)
    homer_sync.sync()
    assert lab.read_text() == CONFIG


@pytest.mark.parametrize('bad', [
    {'url': 'http://192.168.1.47:4533'}, {'url': 'javascript:alert(1)'}, {'url': ''},
    {'url': 'http://u:p@host/'}, {'homer_group': 'Nope'}, {'description': 5}])
def test_rejected_tiles_change_nothing(lab, bad):
    before = (register.project_dir('Demo') / '_project.md').read_text()
    assert app.app.test_client().post('/api/homer/Demo', json=body(**bad)).status_code == 400
    assert lab.read_text() == CONFIG
    assert (register.project_dir('Demo') / '_project.md').read_text() == before


def test_unsafe_states_leave_homer_alone(lab, monkeypatch, tmp_path):
    homer_sync.save('Demo', body())
    good = lab.read_text()
    (register.project_dir('Demo') / '_project.md').write_text('---\nurl: [broken\n---\n')
    register.invalidate()
    with pytest.raises(homer_sync.HomerError):
        homer_sync.sync()
    monkeypatch.setattr(register, 'VAULT_PATH', tmp_path / 'missing')
    register.invalidate()
    with pytest.raises(homer_sync.HomerError):
        homer_sync.sync()
    assert lab.read_text() == good
    with pytest.raises(homer_sync.HomerError):
        homer_sync.render(good.replace('# register:end Demo', ''), {})


def test_backups_are_private_and_pruned(lab):
    for n in range(13):
        homer_sync.save('Demo', body(description=str(n)))
    files = list(homer_sync.BACKUP_DIR.iterdir())
    assert len(files) == homer_sync.KEEP_BACKUPS
    assert all(f.stat().st_mode & 0o077 == 0 for f in files)


def test_crlf_preserved(lab):
    crlf = CONFIG.replace('\n', '\r\n')
    lab.write_bytes(crlf.encode())
    homer_sync.save('Demo', body())
    assert b'\n' not in lab.read_bytes().replace(b'\r\n', b'')
    homer_sync.remove('Demo')
    assert lab.read_bytes() == crlf.encode()


def test_form_suggestions_and_page(lab, monkeypatch):
    d = register.project_dir('Demo')
    (d / 'Demo_summary.md').write_text('---\ntype: x\n---\nOpen `http://192.168.1.47:5070`.\n')
    register.invalidate()
    j = app.app.test_client().get('/api/homer/Demo').get_json()
    assert j['groups'] == ['Media', 'Weather', 'Empty'] and j['listed'] is False
    assert j['values']['url'] == 'http://192.168.1.47:5070'
    assert j['values']['homer_tag'] == 'optiflex'
    assert 'not-a-real-key' not in str(j)
    c = app.app.test_client()
    assert 'id="homer-form"' in c.get('/p/Demo').get_data(as_text=True)
    monkeypatch.setattr(homer_sync, 'CONFIG_PATH', lab.with_name('absent.yml'))
    assert 'id="homer-form"' not in c.get('/p/Demo').get_data(as_text=True)
    assert homer_sync.sync()['status'] == 'disabled'
