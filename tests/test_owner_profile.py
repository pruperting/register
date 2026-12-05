"""Owner profile contracts; no network or paid API calls."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import owner_profile as op


def profile(value='Evidence-based context.'):
    return op.TITLE + '\n\n' + '\n\n'.join('## '+s+'\n'+value for s in op.SECTIONS)+'\n'


@pytest.fixture
def vault(tmp_path, monkeypatch):
    (tmp_path/'projects'/'Demo'/'handoffs').mkdir(parents=True)
    def atomic(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name+'.tmp')
        tmp.write_text(text, encoding='utf-8')
        tmp.replace(path)
    reg = SimpleNamespace(VAULT_PATH=tmp_path, CONVERSATIONS_DIR='ai-conversations',
        invalidate=lambda: None, project_list=lambda: [], project=lambda n: None,
        _is_generated_or_junk=lambda n: n == '_project.md' or n.endswith(('_CONTEXT.md','_summary.md','_RETIRED.md')) or 'sync-conflict' in n,
        _atomic_write=atomic)
    monkeypatch.setitem(sys.modules, 'register', reg)
    monkeypatch.setitem(sys.modules, 'checkpoints', SimpleNamespace(select=lambda p: (None,None)))
    return tmp_path


def source(vault, rel, text):
    path=vault/rel
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(text,encoding='utf-8')
    return path


def generator(calls):
    def make(previous, notes, group):
        calls.append((previous, notes, group))
        return profile(f'Profile revision {len(calls)}.')
    return make


def test_not_enabled_until_bootstrapped(vault):
    assert op.update(vault)['status']=='not bootstrapped'
    assert not op.paths(vault)[1].exists()


def test_bootstrap_dry_run_scope_and_exclusions(vault):
    source(vault,'projects/Demo/handoffs/one.md','old handoff')
    source(vault,'projects/archive/Old/handoffs/a-retired.md','old retired info')
    source(vault,'projects/Demo/Demo_CONTEXT.md','generated duplicate')
    source(vault,'projects/_estate/review-2026-12-01.md','AI advice not evidence')
    source(vault,'projects/_estate/Rupert.md','existing generated profile')
    source(vault,'ai-conversations/chatgpt/Demo/one.md','user conversation')
    source(vault,'personal/diary.md','unrelated note')
    r=op.update(vault,bootstrap=True,include_conversations=True,dry_run=True)
    assert r['chunks']==3
    assert r['scanned_sources']=={'HISTORICAL PROJECT DOCUMENT':2,'HISTORICAL CONVERSATION':1}
    assert not op.paths(vault)[1].exists()
    assert op.paths(vault)[0].read_text()=='existing generated profile'


def test_conversations_opt_in_persists(vault):
    source(vault,'projects/Demo/handoffs/one.md','old handoff')
    source(vault,'ai-conversations/chatgpt/Demo/one.md','raw conversation')
    calls=[]
    make=generator(calls)
    op.update(vault,bootstrap=True,generator=make)
    assert 'raw conversation' not in str(calls)
    op.update(vault,bootstrap=True,include_conversations=True,generator=make)
    assert 'raw conversation' in str(calls[-1])
    assert op.load_state(op.paths(vault)[1])['include_conversations']
    source(vault,'ai-conversations/chatgpt/Demo/two.md','second raw conversation')
    op.update(vault,generator=make)
    assert 'second raw conversation' in str(calls[-1])


def test_incremental_no_repeat_and_manual_edit(vault):
    source(vault,'projects/Demo/handoffs/one.md','initial evidence')
    calls=[]; make=generator(calls)
    op.update(vault,bootstrap=True,generator=make)
    p,state,_=op.paths(vault)
    p.write_text(profile('Owner edited.'))
    assert op.update(vault,generator=make)['status']=='unchanged'
    assert len(calls)==1 and 'Owner edited.' in p.read_text()
    source(vault,'projects/Demo/handoffs/two.md','new evidence')
    op.update(vault,generator=make)
    assert 'Owner edited.' in calls[1][0]
    assert 'new evidence' in str(calls[1][2]) and 'initial evidence' not in str(calls[1][2])
    assert len(op.load_state(state)['processed'])==2


def test_duplicate_historical_copy_not_reprocessed(vault):
    source(vault,'projects/Demo/handoffs/one.md','same evidence')
    calls=[]; make=generator(calls)
    op.update(vault,bootstrap=True,generator=make)
    source(vault,'projects/archive/Old/handoffs/one.md','same evidence')
    assert op.update(vault,generator=make)['batches']==0
    assert len(calls)==1


def test_current_heads_follow_historical_and_lifecycle_inventory(vault,monkeypatch):
    reg=sys.modules['register']
    reg.project_list=lambda:[{'name':'Demo','archived':False,'status':'running'},{'name':'Old','archived':True,'status':'paused'}]
    reg.project=lambda n:{'name':n}
    sys.modules['checkpoints'].select=lambda p:({'created_at':'2026-12-01T12:00:00Z','summary':'Current summary','context':'STATE\n- Current facts'},'ROOT')
    source(vault,'projects/Demo/handoffs/old.md','obsolete facts')
    items=list(op.evidence(vault,False,''))
    assert [i[0] for i in items]==['HISTORICAL PROJECT DOCUMENT','CURRENT ACCEPTED CHECKPOINT','CURRENT PROJECT INVENTORY']
    assert 'Current facts' in items[1][2] and 'Old: archived' in items[2][2]


def test_owner_notes_trigger_and_remain_in_prompt(vault):
    source(vault,'projects/Demo/handoffs/one.md','old')
    calls=[]; make=generator(calls)
    op.update(vault,bootstrap=True,generator=make)
    source(vault,'projects/_estate/Rupert-notes.md','Explicit correction from owner')
    op.update(vault,generator=make)
    assert calls[-1][1]=='Explicit correction from owner'
    source(vault,'projects/Demo/handoffs/two.md','new')
    op.update(vault,generator=make)
    assert calls[-1][1]=='Explicit correction from owner'


def test_failed_response_does_not_advance(vault):
    source(vault,'projects/Demo/handoffs/one.md','old')
    op.update(vault,bootstrap=True,generator=generator([]))
    p,s,_=op.paths(vault); old=(p.read_bytes(),s.read_bytes())
    source(vault,'projects/Demo/handoffs/two.md','new')
    with pytest.raises(op.ProfileError):
        op.update(vault,generator=lambda *a:'## incomplete')
    assert (p.read_bytes(),s.read_bytes())==old
    assert op.update(vault,generator=generator([]))['batches']==1


def test_batches_resume_without_losing_evidence(vault,monkeypatch):
    monkeypatch.setattr(op,'CHUNK_CHARS',100)
    monkeypatch.setattr(op,'BATCH_CHARS',250)
    source(vault,'projects/Demo/handoffs/one.md','x'*500)
    calls=[]; make=generator(calls)
    r=op.update(vault,bootstrap=True,max_batches=1,generator=make)
    assert r['deferred'] and not op.load_state(op.paths(vault)[1])['ready']
    assert op.update(vault,generator=make)['status']=='bootstrap incomplete'
    r=op.update(vault,bootstrap=True,generator=make)
    assert not r['deferred'] and op.load_state(op.paths(vault)[1])['ready']
    keys=[i[0] for call in calls for i in call[2]]
    assert len(keys)==len(set(keys))==5


def test_forced_backfill_revisits_all_sources(vault):
    source(vault,'projects/Demo/handoffs/one.md','old')
    calls=[]; make=generator(calls)
    op.update(vault,bootstrap=True,generator=make)
    assert op.update(vault,bootstrap=True,force=True,generator=make)['batches']==1
    assert len(calls)==2 and calls[1][0]==profile('Profile revision 1.')


def test_redaction_before_evidence_chunking(vault):
    secret='dummy-value-that-must-not-be-sent'
    source(vault,'projects/Demo/handoffs/one.md','MY_API_KEY='+secret+'\ncontact@example.org\nhttps://test.invalid/?token='+secret)
    calls=[]
    op.update(vault,bootstrap=True,generator=generator(calls))
    material=str(calls)
    assert secret not in material and 'contact@example.org' not in material
    assert '[REDACTED]' in material


def test_corrupt_manifest_refused(vault):
    source(vault,'projects/_estate/.rupert-profile-state.json',json.dumps({'version':1,'ready':True,'include_conversations':True,'processed':['bad']}))
    with pytest.raises(op.ProfileError):
        op.update(vault,generator=generator([]))


def test_scheduled_failure_is_independent(vault,monkeypatch,capsys):
    source(vault,'projects/_estate/.rupert-profile-state.json','{}')
    monkeypatch.setattr(op,'update',lambda *a,**k: (_ for _ in ()).throw(RuntimeError('private payload')))
    op.run_scheduled(vault)
    err=capsys.readouterr().err
    assert 'weekly review retained' in err and 'private payload' not in err


def test_response_structure_rejects_missing_empty_or_oversized():
    assert op.validate_profile(profile())==profile()
    with pytest.raises(op.ProfileError):
        op.validate_profile(profile().replace('## '+op.SECTIONS[-1]+'\n',''))
    with pytest.raises(op.ProfileError):
        op.validate_profile(profile().replace('Evidence-based context.',''))
    with pytest.raises(op.ProfileError):
        op.validate_profile(profile('x'*op.PROFILE_MAX))


@pytest.mark.skipif(os.environ.get('REGISTER_PROFILE_OFFLINE')=='1',reason='requires complete Register app')
def test_profile_download_and_review_link(tmp_path,monkeypatch):
    import app
    import register as reg
    monkeypatch.setattr(reg,'VAULT_PATH',tmp_path)
    c=app.app.test_client()
    assert c.get('/api/profile').status_code==404
    source(tmp_path,'projects/_estate/Rupert.md',profile())
    response=c.get('/api/profile?download=1')
    assert response.status_code==200 and response.get_data(as_text=True)==profile()
    assert 'Rupert.md' in response.headers['Content-Disposition']
    assert response.headers['Cache-Control']=='no-store'
    assert '/api/profile?download=1' in c.get('/review').get_data(as_text=True)


def test_profile_normalizes_title_and_outer_fence():
    p = profile()
    assert op.validate_profile('```markdown\n'+p+'```') == p
    assert op.validate_profile(p.replace(op.TITLE, '# Rupert profile')) == p
    assert op.validate_profile(p.split('\n', 1)[1]) == p
    with pytest.raises(op.ProfileError, match='title/preamble'):
        op.validate_profile('Unwanted preamble\n'+p)
    with pytest.raises(op.ProfileError, match='exceeds limit'):
        op.validate_profile(profile('x'*op.PROFILE_MAX))


def test_bootstrap_batch_resize_preserves_progress(vault, monkeypatch):
    monkeypatch.setattr(op, 'CHUNK_CHARS', 48000)
    source(vault, 'projects/Demo/handoffs/large.md', 'x'*250000)
    calls = []
    make = generator(calls)
    r = op.update(vault, bootstrap=True, max_batches=1, generator=make)
    assert r['deferred']
    old = set(op.load_state(op.paths(vault)[1])['processed'])
    r = op.update(vault, bootstrap=True, batch_chars=600000, generator=make)
    assert r['batches'] == 1 and not r['deferred']
    assert not old.intersection(i[0] for i in calls[-1][2])
    assert len(op.load_state(op.paths(vault)[1])['processed']) == 6
    with pytest.raises(op.ProfileError, match='batch-chars'):
        op.update(vault, batch_chars=600000, generator=make)



def test_profile_focus_prefers_conversations(vault):
    source(vault, 'projects/Demo/handoffs/one.md', 'technical detail')
    source(vault, 'ai-conversations/chatgpt/Demo/one.md', 'personal statement')
    items = list(op.evidence(vault, True, ''))
    assert items[0][0] == 'HISTORICAL CONVERSATION'
    assert 'Project landscape' not in op.SECTIONS
    assert 'Who Rupert is' in op.SECTIONS
    assert 'Scope' not in op.SECTIONS


def test_profile_rejects_technical_inventory():
    for detail in ('disk UUID 12345678-1234-1234-1234-123456789012',
                   'server 192.0.2.1', '```bash\necho test\n```'):
        with pytest.raises(op.ProfileError, match='technical identifiers or code'):
            op.validate_profile(profile(detail))
    p = profile().replace('## Broad technology context\nEvidence-based context.',
                          '## Broad technology context\n' + 'x'*1501)
    with pytest.raises(op.ProfileError, match='too detailed'):
        op.validate_profile(p)


def test_refocus_retains_progress_and_accepts_legacy_size(vault):
    source(vault, 'projects/Demo/handoffs/one.md', 'old evidence')
    calls = []
    op.update(vault, bootstrap=True, generator=generator(calls))
    p, state, _ = op.paths(vault)
    legacy = op.TITLE+'\n\n'+('old technical material '*850)
    assert op.PROFILE_MAX < len(legacy) < op.PREVIOUS_MAX
    p.write_text(legacy)
    prior = state.read_bytes()
    preview = op.refocus(vault, dry_run=True, generator=generator(calls))
    assert preview['batches'] == 1 and preview['archive_chunks'] == 0
    assert p.read_text() == legacy and len(calls) == 1
    result = op.refocus(vault, generator=generator(calls))
    assert result['status'] == 'refocused'
    assert calls[-1][0] == legacy and calls[-1][2] == []
    assert state.read_bytes() == prior
    assert op.update(vault, generator=generator(calls))['batches'] == 0


def test_refocus_invalid_output_preserves_profile_and_state(vault):
    source(vault, 'projects/Demo/handoffs/one.md', 'old evidence')
    op.update(vault, bootstrap=True, generator=generator([]))
    p, s, _ = op.paths(vault)
    old = p.read_bytes(), s.read_bytes()
    with pytest.raises(op.ProfileError):
        op.refocus(vault, generator=lambda *a: 'bad response')
    assert (p.read_bytes(), s.read_bytes()) == old
