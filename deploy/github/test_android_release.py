import hashlib
import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / 'android/release'
SHA = 'a' * 40


def test_release_is_scoped_to_successful_main_push():
    workflow = yaml.safe_load((ROOT / '.github/workflows/deploy.yml').read_text())
    assert workflow['permissions'] == {}
    jobs = workflow['jobs']
    job = jobs['android-release']
    assert job['needs'] == ['required-ci', 'restart']
    assert job['environment'] == 'android-release'
    assert job['runs-on'] == 'ubuntu-24.04'
    assert job['permissions'] == {'contents': 'write'}
    assert all(j.get('permissions', {}).get('contents') != 'write'
               for key, j in jobs.items() if key != 'android-release')
    assert set(job['if'].strip().split(' && ')) == {
        "github.event_name == 'push'", "github.ref == 'refs/heads/main'",
        "github.run_attempt == '1'", "needs.required-ci.result == 'success'",
        "needs.restart.result == 'success'", "needs.required-ci.outputs.android_tag != ''",
    }
    checkout, download, sign, publish = job['steps']
    assert checkout['with']['persist-credentials'] is False
    assert download['uses'].startswith('actions/download-artifact@')
    assert download['with']['name'] == 'zateya-unsigned-${{ github.sha }}'
    assert 'run-id' not in download['with']
    assert 'gradle' not in str(job).lower()
    assert 'android/release/sign.sh' in sign['run']
    assert 'android/release/publish.sh' in publish['run']
    for key in ('ZATEYA_KS_PASSWORD', 'ZATEYA_KEYSTORE_BASE64'):
        assert sign['env'][key] == '${{ secrets.' + key + ' }}'
        assert key not in str([checkout, download, publish])


@pytest.mark.parametrize('case', ['new', 'invalid', 'mismatch', 'corrupt', 'moved', 'published'])
def test_publication(tmp_path, case):
    gh = tmp_path / 'gh'
    gh.write_text("""#!/usr/bin/env bash
set -eu
echo "$*" >> calls
case "$*" in
  "api "*" --method POST "*) [[ $CASE == new || $CASE == corrupt || $CASE == moved ]] ;;
  "api repos/test/repo/git/ref/tags/android-v0.1.1 "*)
    if [[ $CASE == mismatch || ( $CASE == moved && -f downloaded ) ]]; then
      echo deadbeef
    else
      cat revision.txt
    fi ;;
  "release view "*) [[ $CASE == published ]] ;;
  "release create "*) ;;
  "release download "*)
    touch downloaded
    while [[ $1 != -D ]]; do shift; done
    cp Zateya.apk SHA256SUMS revision.txt "$2/"
    if [[ $CASE == corrupt ]]; then echo changed >> "$2/Zateya.apk"; fi ;;
  "release edit "*) ;;
  *) exit 2 ;;
esac
""")
    gh.chmod(0o755)
    (tmp_path / 'Zateya.apk').write_bytes(b'apk')
    (tmp_path / 'SHA256SUMS').write_text(hashlib.sha256(b'apk').hexdigest() + '  Zateya.apk\n')
    (tmp_path / 'revision.txt').write_text(SHA + '\n')
    tag = 'android-v0.1.x' if case == 'invalid' else 'android-v0.1.1'
    result = subprocess.run([RELEASE / 'publish.sh', 'test/repo', tag, tmp_path],
                            env={'PATH': f"{tmp_path}:{os.defpath}", 'CASE': case})
    calls = tmp_path / 'calls'
    if case == 'invalid':
        assert result.returncode and not calls.exists()
        return
    log = calls.read_text()
    assert '--clobber' not in log and 'PATCH' not in log
    if case == 'new':
        assert result.returncode == 0
        assert 'ref=refs/tags/android-v0.1.1' in log and f'sha={SHA}' in log
        assert '--draft ' in log and 'Zateya.apk SHA256SUMS revision.txt' in log
        assert log.index('release download') < log.index('release edit')
        assert '--draft=false' in log and '--latest' in log
    else:
        assert result.returncode and 'release edit' not in log
        if case in ('mismatch', 'published'):
            assert 'release create' not in log
