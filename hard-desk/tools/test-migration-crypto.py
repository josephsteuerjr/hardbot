"""Real Windows encryption profile migration, including deferred manual import."""
import json
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
base = Path(os.environ.get('HARD_QA_ROOT', repo / '_local/redesign-2026-10-09')) / 'migration-crypto'
base.mkdir(parents=True, exist_ok=True)
lab = Path(tempfile.mkdtemp(prefix='run-', dir=base))
roaming = lab / 'Roaming'
legacy = roaming / 'Хард-сотрудник'
legacy.mkdir(parents=True)
env = dict(os.environ)
env.pop('ELECTRON_RUN_AS_NODE', None)

def fixture(directory, make=False):
    directory.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(['node', str(repo / 'hard-desk/tools/run-electron-test.cjs'),
        str(repo / 'hard-desk/tools/test-install-data.cjs')],
        cwd=repo / 'hard-desk', env=dict(env, HARD_INSTALL_QA_DATA=str(directory), HARD_INSTALL_QA_MAKE='1' if make else '0', HARD_INSTALL_QA_FIELD_ONLY='0' if make else '1'),
        capture_output=True, text=True, encoding='utf-8', timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode:
        raise RuntimeError(done.stdout + done.stderr)
    assert 'Real DPAPI tokens' in done.stdout

def migrate(target, queued=False):
    code = '''const {buildSync}=require('esbuild'),vm=require('node:vm'),path=require('node:path');
const m={exports:{}};vm.runInNewContext(buildSync({entryPoints:['src/main/migration.ts'],bundle:true,platform:'node',format:'cjs',write:false}).outputFiles[0].text,{module:m,exports:m.exports,require,Buffer});
if(process.argv[4]==='queued')m.exports.queueImport(process.argv[1],process.argv[2]);
m.exports.migrateData(process.argv[2],process.argv[3],'soft');'''
    subprocess.run(['node', '-e', code, str(legacy), str(target), str(roaming), 'queued' if queued else 'auto'],
        cwd=repo / 'hard-desk', env=env, check=True, capture_output=True, timeout=30)

fixture(legacy, True)
(legacy / 'settings.json').write_text(json.dumps({'fieldServer':'https://synthetic.invalid',
    'fieldDevice':{'id':101,'telegram_id':101},'theme':'dark'}), encoding='utf-8')
owner = hashlib.sha256(b'https://synthetic.invalid\nuid:101').hexdigest()
draft_name = 'draft-' + hashlib.sha256((owner + '\nsoft\nSYNTHETIC').encode()).hexdigest() + '.bin'
protected = {name:(legacy / name).read_bytes() for name in ('field.key','calls-pending.bin','Local State',draft_name)}
automatic = lab / 'automatic'
migrate(automatic)
# Validate only migrated employee material, without copying extra witnesses.
for target, queued in ((automatic,False),(lab / 'manual',True)):
    if queued:
        fixture(target, True)  # initialize a different destination profile key
        occupied = {p.name: p.read_bytes() for p in target.iterdir() if p.suffix in ('.key', '.bin') or p.name == 'Local State'}
        try:
            migrate(target, True)
        except subprocess.CalledProcessError as error:
            assert 'уже есть настройки' in error.stderr.decode('utf-8', errors='replace')
        else:
            raise AssertionError('Explicit migration replaced an occupied profile')
        assert all((target / name).read_bytes() == content for name, content in occupied.items())
        # Leave Chromium's initialized key, with no existing identity or work.
        assert target.resolve().is_relative_to(lab.resolve())
        for name in occupied:
            if name != 'Local State':
                (target / name).unlink()
        migrate(target, True)
    for name, content in protected.items():
        assert (target / name).read_bytes() == content
    fixture(target)
    assert json.loads((target / 'settings.json').read_text())['fieldDevice']['telegram_id'] == 101
    assert not (target / 'migration-request.json').exists()

# Analyst: the pult computer key is a raw DPAPI blob of this Windows user. It must move next to the
# migrated settings, or the python side issues a new key and the pult shows up as another device.
sys.path.insert(0, str(repo))
from pult.core import account_session
helper_dir = lab / 'helper'
helper_dir.mkdir()
subprocess.run([str(Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'), '/nologo',
    '/target:winexe', '/platform:x64', '/reference:System.Web.Extensions.dll', '/reference:System.Security.dll',
    '/out:' + str(helper_dir / 'process-check.exe'), str(repo / 'hard-desk/installer/process-check.cs')],
    capture_output=True, text=True, encoding='utf-8', timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)

def migrate_analyst(source, target):
    # The helper compiled from the shipped source protects the settings and judges the computer key.
    code = '''const {buildSync}=require('esbuild'),vm=require('node:vm');process.resourcesPath=process.argv[3];const m={exports:{}};
vm.runInNewContext(buildSync({entryPoints:['src/main/migration.ts'],bundle:true,platform:'node',format:'cjs',write:false}).outputFiles[0].text,{module:m,exports:m.exports,require,Buffer,process});
m.exports.importData(process.argv[1],process.argv[2],'analyst');'''
    subprocess.run(['node', '-e', code, str(source), str(target), str(helper_dir)],
        cwd=repo / 'hard-desk', env=env, check=True, capture_output=True, timeout=60)

old_pult = lab / 'Старый пульт'
old_pult.mkdir()
(old_pult / 'backend-settings.json').write_text(json.dumps({'profiles': {'Synthetic': {
    'url': 'https://synthetic.invalid', 'device_token': 'synthetic'}}, 'active': 'Synthetic'}), encoding='utf-8')
key, public, fingerprint = account_session._identity(old_pult / 'backend-settings.json')
key_bytes = (old_pult / 'analyst-pc-key.bin').read_bytes()
analyst = lab / 'analyst'
migrate_analyst(old_pult, analyst)
assert (analyst / 'analyst-pc-key.bin').read_bytes() == key_bytes
assert (old_pult / 'analyst-pc-key.bin').read_bytes() == key_bytes
settings = json.loads((analyst / 'backend-settings.json').read_text(encoding='utf-8'))
assert settings['token_protection'] == 'windows-dpapi' and settings['profiles']['Synthetic']['device_token'].startswith('dpapi-v1:')
moved_key, moved_public, moved_fingerprint = account_session._identity(analyst / 'backend-settings.json')
assert (moved_fingerprint, moved_public) == (fingerprint, public)
# A key of another user or computer is not readable here: the helper refuses it and the settings still move.
(old_pult / 'analyst-pc-key.bin').write_bytes(b'Synthetic bytes that are not a DPAPI record of this user')
other = lab / 'analyst-foreign'
migrate_analyst(old_pult, other)
assert not (other / 'analyst-pc-key.bin').exists()
other_key, other_public, other_fingerprint = account_session._identity(other / 'backend-settings.json')
assert other_fingerprint != fingerprint
(base / 'RESULTS.json').write_text(json.dumps({'automaticBeforeChromium':True,
    'manualDeferredUntilRestart':True,'realV10ProfileEncryption':True,'tokensQueueDraftReadable':True,
    'identityAndBytesPreserved':True,'occupiedTargetRefusedUnchanged':True,
    'analystKeyMovesWithSettings':True,'unreadableKeyLeftBehind':True}), encoding='utf-8')
print('Real migration passed: v10 profile key, token/queue/draft decryption, preserved uid/bytes, automatic/deferred import, refusal to overwrite existing work; analyst computer key moves with its settings and keeps the device, an unreadable key is left behind.')
