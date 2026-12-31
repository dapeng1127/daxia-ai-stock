"""Source-level QA portable path safety; frozen behavior is tested in Windows CI."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daxia.portable_qa import configure_portable_qa_data

SHA = '18e99a5ca8ba93fff1cb4626771e43ee9ab1c445'


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve()
        legacy = path / 'legacy'
        legacy.mkdir()
        (legacy / 'DaxiaAI').mkdir()
        sentinel = legacy / 'DaxiaAI' / 'preserve.txt'
        sentinel.write_bytes(b'do not modify old data')
        exe_dir = path / 'portable'
        exe_dir.mkdir()
        exe = exe_dir / 'DaxiaAI.exe'
        exe.touch()
        marker = exe_dir / 'BUILD_SHA'
        target = exe_dir / 'R4-Test-Data'
        env = {'LOCALAPPDATA': str(legacy)}
        assert configure_portable_qa_data(executable=exe, frozen=True, env=env) is None
        assert env['LOCALAPPDATA'] == str(legacy) and not target.exists()
        marker.write_text(SHA + '\n', encoding='ascii')
        assert configure_portable_qa_data(executable=exe, frozen=False, env=env) is None
        assert env['LOCALAPPDATA'] == str(legacy) and not target.exists()
        assert configure_portable_qa_data(executable=exe, frozen=True, env=env) == target
        assert env['LOCALAPPDATA'] == str(target) and target.is_dir()
        # Direct launch and a portable launcher have one consistent location.
        (target / 'DaxiaAI').mkdir()
        state = target / 'DaxiaAI' / 'existing.txt'
        state.write_bytes(b'keep prior portable data')
        assert configure_portable_qa_data(executable=exe, frozen=True, env=env) == target
        assert sentinel.read_bytes() == b'do not modify old data'
        assert state.read_bytes() == b'keep prior portable data'
        for invalid in ('not-a-sha', SHA + '\n\n', SHA + ' ', 'z'*40):
            marker.write_text(invalid, encoding='ascii')
            env['LOCALAPPDATA'] = str(legacy)
            try:
                configure_portable_qa_data(executable=exe, frozen=True, env=env)
            except ValueError:
                pass
            else:
                raise AssertionError('invalid marker was accepted')
            assert env['LOCALAPPDATA'] == str(legacy)
        marker.write_text(SHA, encoding='ascii')
        # No link checks are skipped silently: use a dedicated fixture and report platform limitation.
        separate = path / 'unsafe'
        separate.mkdir()
        other = separate / 'DaxiaAI.exe'
        other.touch()
        (separate / 'BUILD_SHA').write_text(SHA, encoding='ascii')
        try:
            (separate / 'R4-Test-Data').symlink_to(legacy, target_is_directory=True)
        except OSError as exc:
            print(f'Symlink fixture unavailable: {type(exc).__name__} (platform permissions); normal path checks ran')
        else:
            try:
                configure_portable_qa_data(executable=other, frozen=True, env=env)
            except ValueError:
                pass
            else:
                raise AssertionError('link to legacy data was accepted')
        assert sentinel.read_bytes() == b'do not modify old data'
        print('PASS: marked portable override, legacy/source compatibility, non-overwrite, malformed marker rejection, portable path safety')


if __name__ == '__main__':
    main()
