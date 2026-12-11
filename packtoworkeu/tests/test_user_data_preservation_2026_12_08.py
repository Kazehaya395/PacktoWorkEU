"""Regression coverage for preserving user data during edits and seed sync."""
from types import SimpleNamespace

from packtoworkeu.application import seed_manager as sm


def test_quoted_and_unquoted_comment_records_roundtrip(tmp_path):
    src = tmp_path / 'source.csv'
    src.write_text('name,careers_url,provider,notes\n'
                   '"# quoted",,auto,"keep, quoted"\n'
                   '# unquoted,,,keep\n'
                   'Example,https://example.test/jobs,auto,ok\n', encoding='utf-8')
    before = sm.read_seed_rows(src)
    dest = tmp_path / 'dest.csv'
    sm.write_seed_rows(dest, before['columns'], before['rows'])
    after = sm.read_seed_rows(dest)
    assert [r['__raw__'] for r in after['rows'][:2]] == [
        '"# quoted",,auto,"keep, quoted"', '# unquoted,,,keep']
    assert after['rows'][0]['notes'] == 'keep, quoted'
    assert after['rows'][2]['careers_url'] == 'https://example.test/jobs'


def test_sync_keeps_custom_urls_and_metadata(tmp_path, monkeypatch):
    seeds = tmp_path / 'seeds'; seeds.mkdir()
    bundled = tmp_path / 'bundled.csv'
    bundled.write_text('name,careers_url,provider,notes\nAcme,https://example.test/bundled,auto,default\n', encoding='utf-8')
    ats = seeds / 'ats.csv'; career = seeds / 'career.csv'
    for p in (ats, career):
        p.write_text('name,careers_url,provider,notes\nAcme,https://example.test/custom,auto,my note\n', encoding='utf-8')
    monkeypatch.setattr(sm, 'SEEDS_DIR', seeds)
    monkeypatch.setattr(sm, 'bundled_ats_path', lambda: bundled)
    monkeypatch.setattr(sm, 'bundled_career_path', lambda: bundled)
    monkeypatch.setattr(sm, 'user_ats_path', lambda: ats)
    monkeypatch.setattr(sm, 'user_career_path', lambda: career)
    monkeypatch.setattr(sm, 'ensure_user_seeds', lambda force=False: None)
    from packtoworkeu.services import data_ownership
    monkeypatch.setattr(data_ownership, 'register_artifacts', lambda *a: None)
    monkeypatch.setattr(data_ownership, 'register_empty_directory', lambda *a: None)
    sm._sync_to_revision(log_fn=lambda *_: None)
    for path in (ats, career):
        rows = sm.read_seed_rows(path)['rows']
        assert rows[0]['careers_url'] == 'https://example.test/custom'
        assert rows[0]['notes'] == 'my note'
        assert rows[1]['careers_url'] == 'https://example.test/bundled'
    assert list((seeds / 'backup').rglob('ats.csv'))


def test_application_note_prefilled_and_save_guard(monkeypatch):
    from packtoworkeu.ui.tabs import applications as app
    values = ['Acme', 'Engineer', 'saved', '', 'https://example.test/job', '  keep me  ']
    class Notes:
        text_value = None
        def setText(self, value): self.text_value = value
        def text(self): return self.text_value
    notes = Notes()
    obj = SimpleNamespace(_selected_row_values=lambda: values, _editing_url=None,
                          status_combo=SimpleNamespace(findData=lambda s: 0, setCurrentIndex=lambda n: None,
                                                       currentData=lambda: 'applied'),
                          notes_edit=notes, form=SimpleNamespace(show=lambda: None), db_path='unused',
                          _log_change=lambda *a: None, status_message=SimpleNamespace(emit=lambda *a: None),
                          load_applications=lambda: None, _hide_form=lambda: None,
                          data_changed=SimpleNamespace(emit=lambda: None))
    saved = []
    monkeypatch.setattr(app.db, 'upsert_application', lambda *a, **k: saved.append(k))
    app.ApplicationsTab._on_select(obj)
    assert notes.text() == '  keep me  '
    app.ApplicationsTab._update_application(obj)
    assert saved[-1]['notes'] == '  keep me  '
    notes.setText('')
    app.ApplicationsTab._update_application(obj)
    assert saved[-1]['notes'] == ''
    values[4] = 'https://example.test/other'
    app.ApplicationsTab._update_application(obj)
    assert len(saved) == 2
