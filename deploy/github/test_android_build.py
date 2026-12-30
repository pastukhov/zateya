from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'android/release'


def run(repo, *args, check=True):
    return subprocess.run(args, cwd=repo, capture_output=True, text=True, check=check)


@pytest.fixture
def repo(tmp_path):
    run(tmp_path, 'git', 'init', '-b', 'main')
    run(tmp_path, 'git', 'config', 'user.name', 'Test')
    run(tmp_path, 'git', 'config', 'user.email', 'test@example.org')
    run(tmp_path, 'git', 'commit', '--allow-empty', '-m', 'base')
    return tmp_path


def commit(repo, path):
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('change')
    run(repo, 'git', 'add', path)
    run(repo, 'git', 'commit', '-m', path)


def test_first_release_and_skipped_push(repo):
    prepare = SCRIPTS / 'prepare.sh'
    assert run(repo, prepare, '').stdout == 'android-v0.1.1\n'
    run(repo, 'git', 'tag', 'android-v0.1.1')
    commit(repo, 'android/README.md')
    commit(repo, 'backend/main.py')
    assert run(repo, prepare, 'android-v0.1.1').stdout == ''
    commit(repo, 'android/app/src/main/Main.kt')
    commit(repo, 'README.md')
    assert run(repo, prepare, 'android-v0.1.1').stdout == 'android-v0.1.2\n'


@pytest.mark.parametrize(('tag', 'next_tag'), [
    ('android-v0.1.999', 'android-v0.2.0'), ('android-v0.999.999', 'android-v1.0.0'),
])
def test_gradle_change_and_rollover(repo, tag, next_tag):
    run(repo, 'git', 'tag', tag)
    commit(repo, 'android/gradle/wrapper/gradle-wrapper.properties')
    assert run(repo, SCRIPTS / 'prepare.sh', tag).stdout.strip() == next_tag


def test_reject_unknown_or_diverged_release(repo):
    prepare = SCRIPTS / 'prepare.sh'
    for tag in ['android-v0.1.2', 'latest']:
        assert run(repo, prepare, tag, check=False).returncode
    run(repo, 'git', 'checkout', '-b', 'other')
    commit(repo, 'android/settings.gradle.kts')
    run(repo, 'git', 'tag', 'android-v0.1.2')
    run(repo, 'git', 'checkout', 'main')
    assert run(repo, prepare, 'android-v0.1.2', check=False).returncode


def test_version_code(repo):
    version = SCRIPTS / 'version.sh'
    assert run(repo, version, 'android-v0.1.1').stdout == '0.1.1 2\n'
    for tag in ['v0.1.1', '0.1.1', 'android-v0.1.01', 'android-v0.1.1-beta', 'android-v0.0.999', 'android-v0.1.1000',
                'android-v2101.0.0', 'android-v18446744073709551616.1.1']:
        assert run(repo, version, tag, check=False).returncode


def test_ci_builds_without_signing():
    ci = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    assert ci['permissions'] == {'contents': 'read'}
    assert 'android_tag' in ci[True]['workflow_call']['outputs']
    job = ci['jobs']['gateway-tests']
    steps = job['steps']
    build = next(s for s in steps if './gradlew' in s.get('run', ''))
    for task in ['testDebugUnitTest', 'lintDebug', 'assembleDebug ', 'assembleDebugAndroidTest',
                 'assembleRelease']:
        assert task in build['run']
    assert build['env'] == {'ANDROID_TAG': '${{ steps.android.outputs.android_tag }}'}
    assert '${{' not in build['run']
    assert 'release/version.sh "$ANDROID_TAG"' in build['run']
    select = next(s for s in steps if 'gh api --paginate' in s.get('run', ''))
    assert "github.event_name == 'push'" in select['if']
    assert "github.ref == 'refs/heads/main'" in select['if']
    assert select['shell'] == 'bash'
    assert '.draft == false' in select['run'] and '.prerelease == false' in select['run']
    assert 'startswith("android-v")' in select['run']
    uploads = {s['with']['name']: s for s in steps if 'upload-artifact' in s.get('uses', '')}
    assert 'zateya-android-debug' in uploads
    unsigned = uploads['zateya-unsigned-${{ github.sha }}']
    assert unsigned['with']['path'].endswith('/app-release-unsigned.apk')
    assert "android_tag != ''" in unsigned['if']


def test_release_lookup_across_pages_and_api_failure(repo):
    ci = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    steps = ci['jobs']['gateway-tests']['steps']
    script = next(s['run'] for s in steps if s.get('id') == 'android')
    (repo / 'android').mkdir()
    (repo / 'android/release').symlink_to(SCRIPTS)
    run(repo, 'git', 'tag', 'android-v0.1.4')
    commit(repo, 'android/settings.gradle.kts')
    setup = 'GITHUB_OUTPUT=out\n'
    pages = """gh() {
      cat <<'JSON'
[{"tag_name":"v9","draft":false,"prerelease":false,"published_at":"2026-12-31"},
 {"tag_name":"android-v0.1.6","draft":true,"prerelease":false,"published_at":null},
 {"tag_name":"android-v0.1.8","draft":true,"prerelease":false,"published_at":null},
 {"tag_name":"android-v0.1.5","draft":false,"prerelease":true,"published_at":"2026-12-31"}]
[{"tag_name":"android-v0.1.4","draft":false,"prerelease":false,"published_at":"2026-12-30"},
 {"tag_name":"android-v0.1.3","draft":false,"prerelease":false,"published_at":"2026-12-29"}]
JSON
}
"""
    run(repo, 'bash', '-eo', 'pipefail', '-c', setup + pages + script)
    assert (repo / 'out').read_text() == 'android_tag=android-v0.1.7\n'
    failed = setup + 'gh() { return 1; }\n' + script
    assert run(repo, 'bash', '-eo', 'pipefail', '-c', failed, check=False).returncode


@pytest.mark.parametrize('previous', ['', 'android-v0.1.0'])
def test_next_push_after_interrupted_publication(repo, previous):
    if previous:
        run(repo, 'git', 'tag', previous)
    commit(repo, 'android/app/src/main/Main.kt')
    run(repo, 'git', 'tag', 'android-v0.1.1')
    commit(repo, 'README.md')
    assert run(repo, SCRIPTS / 'prepare.sh', previous).stdout == 'android-v0.1.2\n'
    run(repo, 'git', 'tag', 'android-v0.1.2')
    commit(repo, 'backend/main.py')
    assert run(repo, SCRIPTS / 'prepare.sh', 'android-v0.1.2').stdout == ''


def test_tag_lookup_error_is_fatal(tmp_path):
    result = run(tmp_path, SCRIPTS / 'prepare.sh', '', check=False)
    assert result.returncode and not result.stdout
